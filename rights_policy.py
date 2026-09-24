"""Rights clearance is a separate, manually recorded publication decision."""
import hashlib
import json


def binding(project, assets, licenses):
    basis = {
        'project': {k: project.get(k) for k in ('source','rights_status','usage_restriction','attribution') if k in project},
        'assets': sorted(({'id': a['id'], **{k: a['data'].get(k) for k in ('sha256','path','source_url','source_page','public_status','usage_restriction','rights_status') if k in a['data']}} for a in assets), key=lambda x: x['id']),
        'licenses': sorted(({'id': x['id'], **x['data']} for x in licenses), key=lambda x: x['id']),
    }
    raw = json.dumps(basis, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
    return hashlib.sha256(raw).hexdigest()


def clearance(project_id, platform, project, assets, licenses, approvals):
    current = binding(project, assets, licenses)
    row = next((x for x in approvals if x['project_id'] == project_id and x['platform'] == platform and x['binding'] == current), None)
    return {'status': 'publish_cleared' if row else 'rights_pending', 'binding': current,
            'platform': platform, 'owner': row['owner'] if row else None, 'evidence_ref': row['evidence_ref'] if row else None,
            'rationale': row['rationale'] if row else None, 'approved_at': row['approved_at'] if row else None}
