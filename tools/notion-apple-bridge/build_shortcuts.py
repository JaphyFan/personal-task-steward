"""Build one reusable Shortcuts workflow; never embed task data in the installer."""
import plistlib
from pathlib import Path
import uuid


def uid(): return str(uuid.uuid4()).upper()
def ref(identifier, name): return {'Type':'ActionOutput','OutputUUID':identifier,'OutputName':name}
def token(identifier, name): return {'Value':ref(identifier,name),'WFSerializationType':'WFTextTokenAttachment'}
def text_token(identifier,name):
    return {'Value':{'string':'\ufffc','attachmentsByRange':{'{0, 1}':ref(identifier,name)}},'WFSerializationType':'WFTextTokenString'}


def workflow():
    actions=[]
    def add(kind, **params):
        identifier=params.setdefault('UUID',uid())
        actions.append({'WFWorkflowActionIdentifier':'is.workflow.actions.'+kind,'WFWorkflowActionParameters':params})
        return identifier
    def get(key): return add('getvalueforkey',WFDictionaryKey=key,WFInput=token(data,'Dictionary'))
    def begin(identifier,name,value,condition=4,number=False):
        group=uid()
        args={'WFCondition':condition,'GroupingIdentifier':group,'WFControlFlowMode':0,
              'WFInput':{'Type':'Variable','Variable':token(identifier,name)}}
        if number:
            args['WFInput']['Variable']['Value']['Aggrandizements']=[{'Type':'WFCoercionVariableAggrandizement','CoercionItemClass':'WFNumberContentItem'}]
        args['WFNumberValue' if number else 'WFConditionalActionString']=value
        add('conditional',**args);return group
    def end(group): return add('conditional',GroupingIdentifier=group,WFControlFlowMode=2)
    def guard_one(identifier,name):
        count=add('count',Input=token(identifier,name))
        group=begin(count,'Count','1',5,True);add('exit');end(group)
    def different_text(identifier,name,expected):
        converted=add('gettext',WFTextActionText=text_token(identifier,name))
        group=uid()
        add('conditional',WFCondition=5,GroupingIdentifier=group,WFControlFlowMode=0,
            WFInput={'Type':'Variable','Variable':token(converted,'Text')},
            WFConditionalActionString=text_token(expected,'Dictionary Value'))
        add('exit');end(group)
    # Keep native references inside each branch: getters accepted If Result,
    # but native edit actions stalled through that intermediate in macOS QA.
    def process(matches, image_item='Repeat Item'):
        guard_one(matches,'Reminders')
        expected_list=get('match_list')
        actual_list=add('properties.reminders',WFInput=token(matches,'Reminders'),WFContentItemPropertyName='List')
        different_text(actual_list,'List',expected_list)
        mode=get('write_any')
        group=begin(mode,'Dictionary Value','1',number=True)
        current_url=add('properties.reminders',WFInput=token(matches,'Reminders'),WFContentItemPropertyName='URL')
        expected_url=get('expected_url')
        different_text(current_url,'URL',expected_url)
        end(group)
        mode=get('write_url')
        group=begin(mode,'Dictionary Value','1',number=True)
        url=get('url')
        add('setters.reminders',WFInput=token(matches,'Reminders'),WFContentItemPropertyName='URL',Mode='Set',WFReminderContentItemURL=text_token(url,'Dictionary Value'))
        end(group)
        mode=get('write_tags')
        group=begin(mode,'Dictionary Value','1',number=True)
        values=get('tags')
        add('setters.reminders',WFInput=token(matches,'Reminders'),WFContentItemPropertyName='Tags',Mode='Set',WFReminderContentItemTags=token(values,'Dictionary Value'))
        end(group)
        mode=get('write_images')
        group=begin(mode,'Dictionary Value','1',number=True)
        images=get('images')
        loop=uid()
        add('repeat.each',WFInput=token(images,'Dictionary Value'),GroupingIdentifier=loop,WFControlFlowMode=0)
        add('base64encode',WFEncodeMode='Decode',WFInput={'Value':{'Type':'Variable','VariableName':image_item},'WFSerializationType':'WFTextTokenAttachment'})
        files=add('repeat.each',GroupingIdentifier=loop,WFControlFlowMode=2)
        add('setters.reminders',WFInput=token(matches,'Reminders'),WFContentItemPropertyName='Images',Mode='Set',WFReminderContentItemImages=token(files,'Repeat Results'))
        end(group)
        names=add('properties.reminders',WFInput=token(matches,'Reminders'),WFContentItemPropertyName='Tags')
        pictures=add('properties.reminders',WFInput=token(matches,'Reminders'),WFContentItemPropertyName='Images')
        filenames=add('properties.files',WFInput=token(pictures,'Images'),WFContentItemPropertyName='Name')
        visible_url=add('properties.reminders',WFInput=token(matches,'Reminders'),WFContentItemPropertyName='URL')
        parent=add('properties.reminders',WFInput=token(matches,'Reminders'),WFContentItemPropertyName='Parent Reminder')
        parent_count=add('count',Input=token(parent,'Parent Reminder'))
        parent_urls=add('properties.reminders',WFInput=token(parent,'Parent Reminder'),WFContentItemPropertyName='URL')
        children=add('properties.reminders',WFInput=token(matches,'Reminders'),WFContentItemPropertyName='Subtasks')
        child_count=add('count',Input=token(children,'Subtasks'))
        child_urls=add('properties.reminders',WFInput=token(children,'Subtasks'),WFContentItemPropertyName='URL')
        slots=[('URL',visible_url,'URL'),('Tags',names,'Tags'),('Images',filenames,'Name'),
               ('Parent Count',parent_count,'Count'),('Parent URLs',parent_urls,'URL'),
               ('Child Count',child_count,'Count'),('Child URLs',child_urls,'URL')]
        output='';attachments={}
        for label,identifier,name in slots:
            output+=('' if not output else '\n')+label+':\n'
            attachments['{'+str(len(output))+', 1}']=ref(identifier,name)
            output+='\ufffc'
        result=add('gettext',WFTextActionText={'Value':{'string':output,'attachmentsByRange':attachments},'WFSerializationType':'WFTextTokenString'})
        add('output',WFOutput=text_token(result,'Text'))
    initial=add('gettext',WFTextActionText={'Value':{'string':'\ufffc','attachmentsByRange':{'{0, 1}':{'Type':'ExtensionInput'}}},'WFSerializationType':'WFTextTokenString'})
    data=add('detect.dictionary',WFInput=token(initial,'Text'))
    notes=get('match_notes')
    title=get('match_title')
    completed=get('match_completed')
    matches=add('filter.reminders',WFContentItemFilter={'Value':{
        'WFActionParameterFilterTemplates':[
            {'Operator':4,'Values':{'String':text_token(notes,'Dictionary Value')},'Property':'Notes','Removable':True},
            {'Operator':4,'Values':{'String':text_token(title,'Dictionary Value')},'Property':'Title','Removable':True},
            {'Operator':4,'Values':{'Bool':token(completed,'Dictionary Value')},'Property':'Is Completed','Removable':True}],
        'WFActionParameterFilterPrefix':1,'WFContentPredicateBoundedDate':False},'WFSerializationType':'WFContentPredicateTableTemplate'})
    # Compare complete native ISO text before filtering with its typed Date.
    # Shortcuts implicit ISO Text->Date conversion fails for valid 2100 dates.
    # Never pass reminders through a generic If/Repeat Result to a setter.
    has_due=get('match_has_due');due_text=get('match_due_text')
    group=begin(has_due,'Dictionary Value','1',number=True)
    loop=uid()
    add('repeat.each',WFInput=token(matches,'Reminders'),GroupingIdentifier=loop,WFControlFlowMode=0)
    due=add('properties.reminders',WFInput={'Value':{'Type':'Variable','VariableName':'Repeat Item'},'WFSerializationType':'WFTextTokenAttachment'},WFContentItemPropertyName='Due Date')
    formatted=add('format.date',WFDate=text_token(due,'Due Date'),WFDateFormatStyle='ISO 8601',WFISO8601IncludeTime=True)
    actual=add('gettext',WFTextActionText=text_token(formatted,'Formatted Date'))
    matching=uid()
    add('conditional',WFCondition=4,GroupingIdentifier=matching,WFControlFlowMode=0,
        WFInput={'Type':'Variable','Variable':token(actual,'Text')},
        WFConditionalActionString=text_token(due_text,'Dictionary Value'))
    dated=add('filter.reminders',WFContentItemInputParameter=token(matches,'Reminders'),
        WFContentItemFilter={'Value':{'WFActionParameterFilterTemplates':[
            {'Operator':1003,'Property':'Due Date','Removable':True,
             'Values':{'Date':token(due,'Due Date'),'AnotherDate':token(due,'Due Date')}}],
            'WFActionParameterFilterPrefix':1,'WFContentPredicateBoundedDate':False},
            'WFSerializationType':'WFContentPredicateTableTemplate'})
    process(dated,image_item='Repeat Item 2')
    end(matching)
    add('repeat.each',GroupingIdentifier=loop,WFControlFlowMode=2)
    add('exit')
    add('conditional',GroupingIdentifier=group,WFControlFlowMode=1)
    process(matches)
    end(group)
    return {'WFWorkflowMinimumClientVersionString':'900','WFWorkflowMinimumClientVersion':900,'WFWorkflowClientVersion':'4610',
            'WFWorkflowIcon':{'WFWorkflowIconStartColor':431817727,'WFWorkflowIconGlyphNumber':61440},
            'WFWorkflowActions':actions,'WFWorkflowInputContentItemClasses':['WFStringContentItem','WFGenericFileContentItem'], 'WFWorkflowOutputContentItemClasses':['WFStringContentItem'],
            'WFWorkflowHasOutputFallback':False,'WFWorkflowImportQuestions':[],'WFWorkflowTypes':[],
            'WFQuickActionSurfaces':[],'WFWorkflowHasShortcutInputVariables':True}

if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser();p.add_argument('--output',required=True);a=p.parse_args()
    target=Path(a.output);target.parent.mkdir(parents=True,exist_ok=True)
    target.write_bytes(plistlib.dumps(workflow(),fmt=plistlib.FMT_BINARY))
    print('Built reusable workflow with empty task parameters:',target)
