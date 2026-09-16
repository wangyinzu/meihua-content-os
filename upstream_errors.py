"""Narrow supplier-failure classification; never reconstruct successful output."""
import json
from sseclient import SSEClient


class SupplierUpstreamError(RuntimeError):
    def __init__(self):
        super().__init__('upstream_error')


def is_upstream_failure(result):
    return (isinstance(result, dict) and result.get('status') == 'failed'
            and isinstance(result.get('error'), dict)
            and result['error'].get('code') == 'upstream_error')


def classify_id_mismatch(raw, content_type, error):
    # The successful-response parser remains unchanged. Only its specific
    # identity conflict may carry an independently explicit terminal failure.
    if str(error) != 'sse_response_id_mismatch':
        return False
    if content_type.partition(';')[0].strip().lower() != 'text/event-stream':
        return False
    try:
        records = []
        for event in SSEClient([raw.removeprefix(b'\xef\xbb\xbf')]).events():
            if event.data == '[DONE]':
                if not records or records[-1].get('type') != 'response.failed':
                    return False
                continue
            data = json.loads(event.data)
            if not isinstance(data, dict) or event.event not in ('message', data.get('type')):
                return False
            records.append(data)
        if not records or records[-1].get('type') != 'response.failed':
            return False
        if any(x.get('type') in ('response.completed', 'response.failed', 'response.incomplete', 'error') for x in records[:-1]):
            return False
        return is_upstream_failure(records[-1].get('response'))
    except (ValueError, TypeError, UnicodeError):
        return False
