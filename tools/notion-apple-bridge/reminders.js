// Native Reminders adapter. JSON requests avoid interpolating task text into code.
ObjC.import('Foundation');
function run(argv) {
  const text = $.NSString.stringWithContentsOfFileEncodingError(argv[0], $.NSUTF8StringEncoding, null);
  if (!text) throw Error('request missing');
  const q = JSON.parse(ObjC.unwrap(text)), app = Application('Reminders');
  function date(d) { return d instanceof Date ? d.toISOString() : null; }
  function row(r, l, a) {
    const p=r.properties();
    return {id:p.id,list_id:q.list_id||l.id(),account_id:q.account_id||a.id(),name:p.name,body:p.body||'',
      completed:p.completed,completion_date:date(p.completionDate),
      due_date:date(p.dueDate),allday_due_date:date(p.alldayDueDate),
      remind_me_date:date(p.remindMeDate),modification_date:date(p.modificationDate),
      creation_date:date(p.creationDate),priority:p.priority,flagged:p.flagged};
  }
  function account() {
    const matches=app.accounts().filter(a=>a.id()===q.account_id);
    if(matches.length!==1) throw Error('exact account missing');
    return matches[0];
  }
  function list(a) {
    const matches=a.lists().filter(l=>l.id()===q.list_id);
    if(matches.length!==1) throw Error('exact list missing');
    return matches[0];
  }
  if(q.action!=='get' || !q.id) throw Error('legacy adapter requires an exact read target');
  const a=account(), l=list(a);
  const rr=l.reminders().filter(r=>r.id()===q.id);
  if(rr.length!==1) throw Error('exact reminder missing; never recreate');
  return JSON.stringify(row(rr[0],l,a));
}
