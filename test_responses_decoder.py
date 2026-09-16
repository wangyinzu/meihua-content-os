import json
import unittest
from responses_decoder import decode_response

def message(text='{"ok":true}',id='m'):
    return {'id':id,'type':'message','status':'completed','role':'assistant','content':[{'type':'output_text','text':text}]}
def terminal(output=None):
    return {'type':'response.completed','response':{'id':'r','status':'completed','output':output or [],'usage':{'input_tokens':10,'output_tokens':7,'output_tokens_details':{'reasoning_tokens':2}},'model':'configured-model'}}
def event(d,newline='\n'):
    return ('event: '+d['type']+newline+'data: '+json.dumps(d)+newline+newline).encode()

class DecoderTests(unittest.TestCase):
    def test_json_response(self):
        r=terminal([message()])['response'];self.assertEqual(decode_response(json.dumps(r).encode(),'application/json; charset=utf-8'),r)
    def test_sse_completed_full_output(self):
        self.assertEqual(decode_response(event(terminal([message()])),'text/event-stream')['output'],[message()])
    def test_empty_terminal_uses_done_items(self):
        raw=event({'type':'response.output_item.done','output_index':0,'item':message()})+event(terminal())
        r=decode_response(raw,'text/event-stream');self.assertEqual(r['output'],[message()]);self.assertEqual(r['usage']['output_tokens_details']['reasoning_tokens'],2)
    def test_full_terminal_output_takes_priority(self):
        raw=event({'type':'response.output_item.done','output_index':0,'item':message('old')})+event(terminal([message('new')]))
        self.assertEqual(decode_response(raw,'text/event-stream')['output'],[message('new')])
    def test_formal_parser_multiline_crlf_comment_id(self):
        raw=b'\xef\xbb\xbf: heartbeat\r\nid: 1\r\nevent: response.completed\r\ndata: {"type":"response.completed",\r\ndata: "response":{"id":"r","status":"completed","output":[]}}\r\n\r\n'
        self.assertEqual(decode_response(raw,'text/event-stream')['status'],'completed')
    def test_missing_terminal_rejected(self):
        with self.assertRaisesRegex(ValueError,'terminal_response_missing'):decode_response(event({'type':'response.created','response':{'id':'r'}}),'text/event-stream')
    def test_error_event_rejected(self):
        with self.assertRaisesRegex(ValueError,'sse_error_event'):decode_response(event({'type':'error','message':'error'}),'text/event-stream')
    def test_bad_json_event_rejected(self):
        with self.assertRaises(ValueError):decode_response(b'event: response.completed\ndata: nope\n\n','text/event-stream')
    def test_duplicate_completed_item_rejected(self):
        one=event({'type':'response.output_item.done','output_index':0,'item':message()})
        with self.assertRaisesRegex(ValueError,'duplicate'):decode_response(one+one+event(terminal()),'text/event-stream')
    def test_response_identity_mismatch_rejected(self):
        with self.assertRaisesRegex(ValueError,'id_mismatch'):decode_response(event({'type':'response.created','response':{'id':'other'}})+event(terminal()),'text/event-stream')
    def test_ordered_done_items_and_done_marker(self):
        raw=event({'type':'response.output_item.done','output_index':1,'item':message(id='b')})+event({'type':'response.output_item.done','output_index':0,'item':message(id='a')})+event(terminal())+b'data: [DONE]\n\n'
        self.assertEqual([i['id'] for i in decode_response(raw,'text/event-stream')['output']],['a','b'])
    def test_unsupported_content_type_rejected(self):
        with self.assertRaisesRegex(ValueError,'content_type'):decode_response(b'{}','text/html')
    def test_failed_terminal_retains_usage(self):
        d=terminal();d['type']='response.failed';d['response']['status']='failed'
        r=decode_response(event(d),'text/event-stream');self.assertEqual(r['status'],'failed');self.assertEqual(r['usage']['input_tokens'],10)
    def test_business_json_parse_unchanged(self):
        raw=event({'type':'response.output_item.done','output_index':0,'item':message()})+event(terminal())
        r=decode_response(raw,'text/event-stream');text=''.join(c['text'] for i in r['output'] if i['type']=='message' for c in i['content'] if c['type']=='output_text')
        self.assertEqual(json.loads(text),{'ok':True})
