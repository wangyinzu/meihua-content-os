from cloud_cockpit_snapshot import public_snapshot


def test_public_snapshot_tracks_projection_and_marks_uncached_assets_unavailable():
    previous = {
        'projects': [{'assets': [{'id': 'cached', 'public_image': '/images/cached.webp'}]}],
        'content_library': [{'content_id': 'old'}],
        'production_records': [{'status': 'stale'}],
    }
    view = {
        'projects': [{'id': 'project', 'assets': [
            {'id': 'cached'}, {'id': 'private', 'durable_asset_id': 'private-release-id'}]}],
        'content_library': [{'content_id': 'latest'}],
        'weekly_plan': {'plan_id': 'week-current'},
        'inventory': {'production_candidate_inventory': 14},
        'calls': [{'id': str(i)} for i in range(35)],
        'controls': {'ai_enabled': False},
        'origin': {'as_of': '2026-09-27T10:00:00Z', 'read_at': '2026-09-27T09:59:00Z'},
        'provider_status': 'Degraded', 'error': 'TimeoutError', 'retry_count': 1,
    }
    control = {'ai_enabled': False, 'autonomous_operation': True, 'publishing_disabled': True, 'paused': False}
    result = public_snapshot(view, previous, control, '2026-09-27T10:01:00Z')

    assert result['content_library'] == view['content_library']
    assert result['controls']['ai_enabled'] is False
    assert result['controls']['autonomous_operation'] is True
    assert result['controls']['publishing_disabled'] is True
    assert result['paused'] is False and result['status'] == 'Snapshot'
    assert result['origin']['as_of'] == view['origin']['as_of']
    assert result['origin']['read_at'] == view['origin']['read_at']
    assert result['origin']['snapshot'] is True
    assert result['origin']['control_as_of'] == '2026-09-27T10:01:00Z'
    assert result['projects'][0]['assets'][0]['public_image'] == '/images/cached.webp'
    assert result['projects'][0]['assets'][0]['available'] is True
    assert 'durable_asset_id' not in result['projects'][0]['assets'][1]
    assert result['projects'][0]['assets'][1]['available'] is False
    assert len(result['calls']) == 30
    assert result['production_records'] == []
