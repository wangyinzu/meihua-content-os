"""Content-type based Responses decoding; SSE framing by sseclient-py."""
import json
from sseclient import SSEClient


def decode_response(raw,content_type):
    media_type=content_type.partition(';')[0].strip().lower()
    if media_type=='application/json':
        result=json.loads(raw)
        if not isinstance(result,dict):raise ValueError('responses_object_required')
        return result
    if media_type!='text/event-stream':raise ValueError('unsupported_response_content_type')
    completed_items={};item_indices={};terminal=None;response_id=None;last_sequence=None
    client=SSEClient([raw.removeprefix(b'\xef\xbb\xbf')])
    for event in client.events():
        if event.data=='[DONE]':
            if terminal is None:raise ValueError('sse_done_without_terminal_response')
            continue
        data=json.loads(event.data)
        if not isinstance(data,dict):raise ValueError('sse_event_object_required')
        kind=data.get('type')
        if not isinstance(kind,str):raise ValueError('sse_event_type_missing')
        if event.event not in ('message',kind):raise ValueError('sse_event_type_mismatch')
        if terminal is not None:raise ValueError('sse_event_after_terminal_response')
        sequence=data.get('sequence_number')
        if sequence is not None:
            if type(sequence) is not int or sequence<0 or (last_sequence is not None and sequence<=last_sequence):raise ValueError('sse_sequence_invalid')
            last_sequence=sequence
        response=data.get('response')
        if isinstance(response,dict):
            rid=response.get('id')
            if not isinstance(rid,str) or not rid:raise ValueError('sse_response_id_missing')
            if response_id is not None and rid!=response_id:raise ValueError('sse_response_id_mismatch')
            response_id=rid
        rid=data.get('response_id')
        if rid is not None:
            if response_id is not None and rid!=response_id:raise ValueError('sse_response_id_mismatch')
            response_id=rid
        if kind=='error':raise ValueError('sse_error_event')
        if kind=='response.output_item.done':
            index=data.get('output_index');item=data.get('item')
            if type(index) is not int or index<0 or not isinstance(item,dict) or not isinstance(item.get('id'),str):raise ValueError('sse_done_item_invalid')
            if item.get('type')=='message' and item.get('status')!='completed':raise ValueError('sse_message_not_completed')
            if index in completed_items or item['id'] in item_indices:raise ValueError('sse_done_item_duplicate')
            completed_items[index]=item;item_indices[item['id']]=index
        if kind in ('response.completed','response.failed','response.incomplete'):
            expected=kind.partition('.')[2]
            if not isinstance(response,dict) or response.get('status')!=expected:raise ValueError('sse_terminal_status_mismatch')
            if not isinstance(response.get('output'),list):raise ValueError('sse_terminal_output_invalid')
            terminal=dict(response)
    if terminal is None:raise ValueError('sse_terminal_response_missing')
    if terminal['status']=='completed':
        if terminal.get('error') is not None:raise ValueError('sse_completed_with_error')
        if not terminal['output']:
            terminal['output']=[completed_items[i] for i in sorted(completed_items)]
    return terminal
