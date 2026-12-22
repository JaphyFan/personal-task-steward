import Foundation
import EventKit
import Darwin
import CryptoKit

enum Failure: Error { case blocked(String) }
let iso = ISO8601DateFormatter()
let preciseISO: ISO8601DateFormatter = {let f=ISO8601DateFormatter();f.formatOptions=[.withInternetDateTime,.withFractionalSeconds];return f}()
func stamp(_ d: Date?) -> Any { d.map { preciseISO.string(from:$0) } ?? NSNull() as Any }
func output(_ x: Any) {
    let d = try! JSONSerialization.data(withJSONObject:x,options:[.sortedKeys,.fragmentsAllowed])
    print(String(data:d,encoding:.utf8)!)
}
func wait(_ done: @escaping () -> Bool, seconds: TimeInterval = 60) throws {
    let limit=Date().addingTimeInterval(seconds)
    while !done() && Date()<limit { RunLoop.current.run(until:Date().addingTimeInterval(0.05)) }
    if !done() { throw Failure.blocked("EventKit callback timed out; do not replay") }
}
func dateComponents(_ value: String, day: Bool, zone: TimeZone) throws -> DateComponents {
    var cal=Calendar(identifier:.gregorian);cal.timeZone=zone
    if day {
        let parts=value.prefix(10).split(separator:"-").compactMap {Int($0)}
        guard parts.count==3 else {throw Failure.blocked("invalid date")}
        return DateComponents(calendar:cal,timeZone:cal.timeZone,year:parts[0],month:parts[1],day:parts[2])
    }
    guard let d=iso.date(from:value) else {throw Failure.blocked("invalid timestamp")}
    var c=cal.dateComponents([.year,.month,.day,.hour,.minute,.second],from:d)
    c.calendar=cal;c.timeZone=cal.timeZone
    guard cal.date(from:c) == d else {
        throw Failure.blocked("ambiguous local due time cannot represent the requested instant")
    }
    return c
}
func sourceLink(_ body:String)->String? {
    let matches=body.components(separatedBy:"\n").compactMap { line -> String? in
        let value=line.hasPrefix("Notion: ") ? String(line.dropFirst(8)):line
        return value.range(of:"^https://app\\.notion\\.com/p/[0-9a-f]{32}$",options:.regularExpression) != nil ? value:nil
    }
    return matches.count==1 ? matches[0]:nil
}
var requestData:Data?
var request:[String:Any]?
var phase="pre_save"
func run() throws {
    let raw=try Data(contentsOf:URL(fileURLWithPath:CommandLine.arguments[1]));requestData=raw
    let q=try JSONSerialization.jsonObject(with:raw) as! [String:Any];request=q
    let action=q["action"] as! String
    let zone: TimeZone
    guard let name = (q["timezone"] ?? "system") as? String else {
        throw Failure.blocked("invalid bridge time zone")
    }
    if name == "system" {
        zone = .current
    } else if let explicitZone = TimeZone(identifier:name) {
        zone = explicitZone
    } else {
        throw Failure.blocked("unknown bridge time zone")
    }
    if action=="date_self_test" {
        let c=try dateComponents(q["value"] as! String,day:true,zone:zone)
        output(["year":c.year!,"month":c.month!,"day":c.day!,"has_time":c.hour != nil]);return
    }
    if action=="status" {output(["authorization":EKEventStore.authorizationStatus(for:.reminder).rawValue]);return}
    let store=EKEventStore()
    if action=="authorize" {
        var done=false, granted=false;var error: Error?
        if #available(macOS 14.0, *) {
            store.requestFullAccessToReminders { g,e in granted=g;error=e;done=true }
        } else { store.requestAccess(to:.reminder) {g,e in granted=g;error=e;done=true} }
        try wait({done},seconds:90)
        if let error {throw error}
        output(["granted":granted,"authorization":EKEventStore.authorizationStatus(for:.reminder).rawValue]);return
    }
    let status=EKEventStore.authorizationStatus(for:.reminder)
    guard status.rawValue == 3 else {throw Failure.blocked("Reminders permission is required")}
    if action=="inspect" {
        output(["sources":store.sources.map {["id":$0.sourceIdentifier,"name":$0.title,"type":$0.sourceType.rawValue] as [String:Any]},
                "lists":store.calendars(for:.reminder).map {["id":$0.calendarIdentifier,"name":$0.title,"account_id":$0.source.sourceIdentifier,"writable":$0.allowsContentModifications] as [String:Any]}]);return
    }
    let allowURL=Bundle.main.bundleURL.deletingLastPathComponent().appendingPathComponent("eventkit-allowlist.json")
    let allow=try JSONSerialization.jsonObject(with:Data(contentsOf:allowURL)) as! [String:Any]
    guard let aid=q["account_id"] as? String, aid==allow["account_id"] as? String,
          let source=store.sources.first(where:{$0.sourceIdentifier==aid}) else {throw Failure.blocked("source not allowed")}
    let allowed=Set(allow["list_ids"] as? [String] ?? [])
    let managed=allow["managed_sources"] as? [String:[String]] ?? [:]
    guard !allowed.isEmpty || action=="create_list",
          allowed.allSatisfy({ id in
              guard let links=managed[id], !links.isEmpty else {return false}
              return links.allSatisfy({sourceLink($0)==$0})
          }) else {throw Failure.blocked("every allowed list needs an explicit managed source URL scope")}
    if action=="create_list" {
        guard let name=q["name"] as? String, (allow["create_names"] as? [String] ?? []).contains(name),
              let op=q["operation_id"] as? String,UUID(uuidString:op) != nil,
              !store.calendars(for:.reminder).contains(where:{$0.source==source && $0.title==name}) else {throw Failure.blocked("test list creation not allowed or duplicate")}
        let folder=allowURL.deletingLastPathComponent()
        let lock=folder.appendingPathComponent("calendar-create-dispatch.lock")
        phase="save_started"
        let fd=Darwin.open(lock.path,O_WRONLY|O_CREAT|O_EXCL,0o600)
        guard fd>=0 else {throw Failure.blocked("calendar creation occupied; do not replay")}
        defer {Darwin.close(fd);Darwin.unlink(lock.path)}
        let ledgerURL=folder.appendingPathComponent("calendar-create-intents.json")
        var ledger:[String:Any]=[:]
        if FileManager.default.fileExists(atPath:ledgerURL.path) {
            guard let stored=try JSONSerialization.jsonObject(with:Data(contentsOf:ledgerURL)) as? [String:Any]
            else {throw Failure.blocked("calendar intent ledger invalid; do not reset")}
            ledger=stored
        }
        let key=aid+"|"+name
        guard ledger[key]==nil else {throw Failure.blocked("calendar intent already consumed; reconcile without replay")}
        ledger[key]=["operation_id":op,"account_id":aid,"name":name,"state":"sent","issued_at":preciseISO.string(from:Date())]
        try JSONSerialization.data(withJSONObject:ledger,options:.sortedKeys).write(to:ledgerURL,options:.atomic)
        var consumed=allow
        consumed["create_names"]=(allow["create_names"] as? [String] ?? []).filter{$0 != name}
        try JSONSerialization.data(withJSONObject:consumed,options:.sortedKeys).write(to:allowURL,options:.atomic)
        let c=EKCalendar(for:.reminder,eventStore:store);c.source=source;c.title=name
        phase="save_started"
        try store.saveCalendar(c,commit:true)
        ledger[key]=["operation_id":op,"account_id":aid,"name":name,"state":"saved","calendar_id":c.calendarIdentifier]
        try JSONSerialization.data(withJSONObject:ledger,options:.sortedKeys).write(to:ledgerURL,options:.atomic)
        output(["id":c.calendarIdentifier,"account_id":aid,"name":c.title]);return
    }
    guard let lid=q["list_id"] as? String, allowed.contains(lid),
          let calendar=store.calendar(withIdentifier:lid),calendar.source.sourceIdentifier==aid,
          calendar.allowedEntityTypes.contains(.reminder),calendar.allowsContentModifications else {throw Failure.blocked("exact writable reminder list not allowed")}
    var tasks:[EKReminder]=[]
    if ["get","update","move","migration_get","migrate_url"].contains(action) {
        guard let id=q["id"] as? String,let item=store.calendarItem(withIdentifier:id) as? EKReminder,
              item.calendar.calendarIdentifier==lid else {throw Failure.blocked("exact target missing")}
        tasks=[item]
    } else {
        var fetched: [EKReminder]?;var done=false
        store.fetchReminders(matching:store.predicateForReminders(in:[calendar])) { fetched=$0;done=true }
        try wait({done})
        guard let fetched else {throw Failure.blocked("incomplete reminder read")}
        tasks=fetched
        if action=="snapshot",let urls=q["source_urls"] as? [String],let ids=q["target_ids"] as? [String] {
            guard !urls.isEmpty,urls.allSatisfy({sourceLink($0)==$0}) else {throw Failure.blocked("invalid managed scope")}
            if let permitted=managed[lid],!Set(urls).isSubset(of:Set(permitted)) {throw Failure.blocked("managed source scope not allowed")}
            tasks=tasks.filter { ids.contains($0.calendarItemIdentifier) || $0.url.map{urls.contains($0.absoluteString)} == true }
        }
        if action == "deletion_status" || action == "delete_reminder" {
            guard let id = q["id"] as? String, !id.isEmpty,
                  let link = q["source_url"] as? String, sourceLink(link) == link,
                  managed[lid]?.contains(link) == true
            else { throw Failure.blocked("deletion requires an exact registered reminder and source URL") }
            tasks = tasks.filter { $0.calendarItemIdentifier == id || $0.url?.absoluteString == link }
        }
    }
    if let permitted=managed[lid] {
        guard action != "snapshot" || (q["source_urls"] as? [String] != nil && q["target_ids"] as? [String] != nil)
        else {throw Failure.blocked("shared list needs explicit managed scope")}
        if action != "create" && action != "create_preparation" {
            guard tasks.allSatisfy({ task in
                let link=["migration_get","migrate_url"].contains(action) ? sourceLink(task.notes ?? "") : task.url?.absoluteString
                return link.map{permitted.contains($0)} == true
            })
            else {throw Failure.blocked("unmanaged reminder is outside allowed scope")}
        }
    }
    for task in tasks where !["create","create_preparation","snapshot","get","migration_get","deletion_status"].contains(action) {
        guard ((task.recurrenceRules ?? []).isEmpty &&
              !(task.alarms ?? []).contains(where:{$0.structuredLocation != nil || $0.proximity != .none}))
              || q["preserve_native_features"] as? Bool == true
        else {throw Failure.blocked("native features require explicit preservation; no mutation")}
    }
    func componentDate(_ parts: DateComponents) -> Date? {
        var cal=Calendar(identifier:.gregorian)
        cal.timeZone=parts.timeZone ?? zone
        return cal.date(from:parts)
    }
    func row(_ r:EKReminder)->[String:Any] {
        let dc=r.dueDateComponents
        var midnight=dc
        midnight?.hour=0;midnight?.minute=0;midnight?.second=0
        let alarms=r.alarms ?? []
        var components:[String:Any]=[:]
        if let dc {
            for (key,value) in [("year",dc.year),("month",dc.month),("day",dc.day),("hour",dc.hour),("minute",dc.minute),("second",dc.second)] {
                if let value {components[key]=value}
            }
            components["timezone"]=dc.timeZone?.identifier ?? NSNull() as Any
        }
        let rules=(r.recurrenceRules ?? []).map {rule -> [String:Any] in
            return ["frequency":rule.frequency.rawValue,"interval":rule.interval,
                    "weekdays":(rule.daysOfTheWeek ?? []).map{["day":$0.dayOfTheWeek.rawValue,"week":$0.weekNumber]},
                    "days_of_month":rule.daysOfTheMonth ?? [],"months":rule.monthsOfTheYear ?? [],
                    "positions":rule.setPositions ?? [],"end":stamp(rule.recurrenceEnd?.endDate),
                    "count":rule.recurrenceEnd?.occurrenceCount ?? 0]
        }
        let alarmRows=alarms.map {alarm -> [String:Any] in
            var value:[String:Any]=["absolute":stamp(alarm.absoluteDate),"relative":alarm.relativeOffset]
            if let place=alarm.structuredLocation {
                value["geofence"]=["title":place.title ?? "","latitude":place.geoLocation.map{$0.coordinate.latitude} ?? NSNull() as Any,
                    "longitude":place.geoLocation.map{$0.coordinate.longitude} ?? NSNull() as Any,"radius":place.radius,
                    "proximity":alarm.proximity.rawValue] as [String:Any]
            }
            return value
        }
        return ["id":r.calendarItemIdentifier,"external_id":r.calendarItemExternalIdentifier ?? "",
                "account_id":r.calendar.source.sourceIdentifier,"list_id":r.calendar.calendarIdentifier,"list_name":r.calendar.title,"name":r.title ?? "","body":r.notes ?? "","url":r.url?.absoluteString ?? "",
                "completed":r.isCompleted,"completion_date":stamp(r.completionDate),
                "start_date":stamp(r.startDateComponents.flatMap(componentDate)),
                "due_date":stamp(dc.flatMap(componentDate)),"allday_due_date":stamp(midnight.flatMap(componentDate)),
                "due_has_time":dc?.hour != nil,"remind_me_date":stamp(alarms.count==1 ? alarms[0].absoluteDate:nil),
                "alarms":alarmRows,"due_components":dc == nil ? NSNull() : components as Any,"recurrence":rules,
                "creation_date":stamp(r.creationDate),"modification_date":stamp(r.lastModifiedDate),
                "priority":r.priority,"location":r.location ?? ""]
    }
    if action=="snapshot" {
        var result:[String:Any]=["complete":true,"core_observed_at":preciseISO.string(from:Date()),"account_id":aid,"list_id":lid,"tasks":tasks.map(row)]
        if let urls=q["source_urls"] as? [String],let ids=q["target_ids"] as? [String] {
            result["source_urls"]=urls;result["target_ids"]=ids
        }
        if let selected=q["selected_source_ids"] as? [String] {result["selected_source_ids"]=selected}
        output(result);return
    }
    if action == "deletion_status" || action == "delete_reminder" {
        guard let id = q["id"] as? String, !id.isEmpty,
              let link = q["source_url"] as? String, sourceLink(link) == link,
              managed[lid]?.contains(link) == true
        else { throw Failure.blocked("deletion requires an exact registered reminder and source URL") }

        let siblings = q["sibling_ids"] as? [String] ?? []
        guard (q["sibling_ids"] == nil || q["sibling_ids"] is [String]), Set(siblings).count == siblings.count,
              !siblings.contains(id), siblings.allSatisfy({ !$0.isEmpty })
        else { throw Failure.blocked("invalid deletion pairing scope") }
        let matches = Set(tasks.filter { $0.url?.absoluteString == link }.map { $0.calendarItemIdentifier })
        var binding: [String: Any] = ["id": id, "account_id": aid, "list_id": lid, "source_url": link]
        if q["sibling_ids"] != nil { binding["sibling_ids"] = siblings }
        guard let original = store.calendarItem(withIdentifier: id) else {
            guard action == "deletion_status", matches == Set(siblings),
                  !tasks.contains(where: { $0.calendarItemIdentifier == id })
            else { throw Failure.blocked("original reminder is missing or a replacement remains") }
            output(binding.merging(["state": "missing"]) { _, state in state }); return
        }
        guard let reminder = original as? EKReminder,
              reminder.calendar.calendarIdentifier == lid,
              reminder.calendar.source.sourceIdentifier == aid,
              reminder.url?.absoluteString == link, matches == Set(siblings + [id])
        else { throw Failure.blocked("original reminder moved, its link changed, or its source is duplicated") }
        if action == "deletion_status" {
            output(binding.merging(["state": "present"]) { _, state in state }); return
        }
        guard let op = q["operation_id"] as? String, UUID(uuidString: op) != nil,
              let expected = q["expected"] as? [String: Any],
              NSDictionary(dictionary: row(reminder)).isEqual(to: expected),
              (reminder.recurrenceRules ?? []).isEmpty
        else { throw Failure.blocked("deletion requires the unchanged original non-recurring reminder") }
        phase = "save_started"
        try store.remove(reminder, commit: true)
        output(["id": id, "state": "removed"]); return
    }
    var r:EKReminder
    var moveBefore:[String:Any]?
    if action=="create" || action=="create_preparation" {
        let d=q["desired"] as! [String:Any]
        guard let link=d["url"] as? String,sourceLink(link)==link else {throw Failure.blocked("invalid bridge source")}
        if let permitted=managed[lid],!permitted.contains(link) {throw Failure.blocked("new source is outside managed scope")}
        let same=tasks.filter{$0.url?.absoluteString==link}
        if action=="create" {
            guard same.isEmpty else {throw Failure.blocked("bridge source already exists")}
        } else {
            guard let op=q["operation_id"] as? String,UUID(uuidString:op) != nil,
                  q["reminder_key"] as? String == "reminder1",same.count==1,
                  let primary=same.first,let expected=q["expected_primary"] as? [String:Any],
                  NSDictionary(dictionary:row(primary)).isEqual(to:expected),!primary.isCompleted,
                  (primary.recurrenceRules ?? []).isEmpty,
                  !(primary.alarms ?? []).contains(where:{$0.structuredLocation != nil || $0.proximity != .none}),
                  Set(d.keys)==Set(["url","name","body","completed","due_date","allday_due_date","remind_me_date","priority"]),
                  d["completed"] as? Bool == false,d["name"] as? String == "准备："+(primary.title ?? ""),
                  d["body"] as? String == (primary.notes ?? ""),d["priority"] as? Int == primary.priority,
                  d["allday_due_date"] is NSNull,let when=d["due_date"] as? String,
                  d["remind_me_date"] as? String == when,let at=iso.date(from:when),at>Date(),
                  primary.alarms?.count==1,let mainAt=primary.alarms?.first?.absoluteDate,at<mainAt
            else {throw Failure.blocked("preparation creation needs the exact unique primary, one earlier alarm and unchanged full pre-state")}
        }
        r=EKReminder(eventStore:store);r.calendar=calendar
    } else {
        guard let id=q["id"] as? String,let item=tasks.first(where:{$0.calendarItemIdentifier==id}) else {throw Failure.blocked("exact target missing; do not change pairing")}
        r=item
        if ["get","migration_get"].contains(action) {output(row(r));return}
        guard ["update","move","migrate_url"].contains(action),let expected=q["expected"] as? [String:Any],
              NSDictionary(dictionary:row(r)).isEqual(to:expected) else {throw Failure.blocked("target drift")}
        if action=="move" {
            guard let destination=q["destination_list_id"] as? String,allowed.contains(destination),destination != lid,
                  let target=store.calendar(withIdentifier:destination),target.source.sourceIdentifier==aid,
                  target.allowedEntityTypes.contains(.reminder),target.allowsContentModifications,
                  let desired=q["desired"] as? [String:Any],Set(desired.keys)==Set(["body"]),
                  desired["body"] is String,let link=r.url?.absoluteString,sourceLink(link)==link
            else {throw Failure.blocked("move destination or exact task link not allowed")}
            if let permitted=managed[destination],!permitted.contains(link) {throw Failure.blocked("move source is outside destination scope")}
            moveBefore=row(r);r.calendar=target
        }
    }
    let d=q["desired"] as! [String:Any]
    if action=="migrate_url" {
        guard Set(d.keys)==Set(["url"]),let value=d["url"] as? String,
              sourceLink(r.notes ?? "")==value, r.url==nil || r.url?.absoluteString==value
        else {throw Failure.blocked("migration only stages the registered Notion URL")}
    }
    let permitted=Set(["name","body","url","completed","due_date","allday_due_date","remind_me_date","reminder_dates","priority"])
    guard Set(d.keys).isSubset(of:permitted) else {throw Failure.blocked("unsupported fields")}
    if let v=d["name"] as? String {r.title=v}
    if let v=d["body"] as? String {r.notes=v}
    if let v=d["url"] as? String {
        guard sourceLink(v)==v,managed[lid]?.contains(v)==true,let link=URL(string:v) else {throw Failure.blocked("exact Notion URL required")}
        r.url=link
    }
    if let v=d["completed"] as? Bool {r.isCompleted=v}
    if d.keys.contains("priority") {
        guard let number=d["priority"] as? NSNumber,
              CFGetTypeID(number) != CFBooleanGetTypeID(),
              [0.0,1.0,5.0,9.0].contains(number.doubleValue)
        else {throw Failure.blocked("priority must be none, high, medium or low")}
        r.priority=number.intValue
    }
    if d.keys.contains("due_date") || d.keys.contains("allday_due_date") {
        if let v=d["allday_due_date"] as? String {r.dueDateComponents=try dateComponents(v,day:true,zone:zone)}
        else if let v=d["due_date"] as? String {r.dueDateComponents=try dateComponents(v,day:false,zone:zone)}
        else {r.dueDateComponents=nil;r.startDateComponents=nil}
    }
    guard !(d.keys.contains("reminder_dates") && d.keys.contains("remind_me_date"))
    else {throw Failure.blocked("choose one alarm representation")}
    if d.keys.contains("reminder_dates") {
        guard let values=d["reminder_dates"] as? [String], values.count<=2,
              Set(values).count==values.count else {throw Failure.blocked("zero to two unique absolute alarms required")}
        let dates=try values.map { value -> Date in
            guard let date=iso.date(from:value),date>Date() else {throw Failure.blocked("invalid or expired new alarm; save not issued")}
            return date
        }
        guard Set(dates).count==dates.count else {throw Failure.blocked("duplicate alarm instants")}
        r.alarms=dates.sorted().map {EKAlarm(absoluteDate:$0)}
    } else if d.keys.contains("remind_me_date") {
        let locations=(r.alarms ?? []).filter{$0.structuredLocation != nil || $0.proximity != .none}
        if let v=d["remind_me_date"] as? String,let date=iso.date(from:v) {
            guard date>Date() else {throw Failure.blocked("new alarm already expired; save not issued")}
            r.alarms=locations+[EKAlarm(absoluteDate:date)]
        }
        else {r.alarms=locations}
    }
    phase="save_started"
    try store.save(r,commit:true)
    if let moveBefore {output(["before":moveBefore,"after":row(r)])}
    else {output(row(r))}
}
do {try run()} catch {
    var value:[String:Any]=["error":String(describing:error)]
    if let q=request,let raw=requestData,let action=q["action"] as? String,
       ["create","update","create_preparation","delete_reminder"].contains(action) {
        var binding:[String:Any]=[:]
        for key in ["operation_id","action","account_id","list_id","id","expected","desired"] {binding[key]=q[key] ?? NSNull()}
        value.merge(["adapter":"eventkit","protocol":1,"phase":phase,
                     "outcome":phase=="pre_save" ? "not_saved":"unknown","binding":binding,
                     "request_sha256":SHA256.hash(data:raw).map {String(format:"%02x",$0)}.joined()]) {_,new in new}
    }
    output(value);exit(2)
}
