import os, json, datetime as dt, pytest
os.environ['SOCIAL_SOURCE_CHECK'] = '0'
from social import schedule, captions, validate, dedupe, scoring, config
from social.buffer_client import Buffer, BufferError, _redact

UTC = dt.timezone.utc


def art(**kw):
    c = {'id': 'c1', 'kind': 'article', 'format': 'news', 'category': 'economy', 'region': 'af', 'country': 'Kenya',
         'headline': 'Kenya inflation eases to 4.1% in November', 'summary': 'Consumer prices rose 4.1% year on year.',
         'why': '', 'importance': 2, 'market_moving': False, 'published_at': '2026-12-01T08:00:00Z', 'facts': [],
         'sources': [{'name': 'KNBS', 'url': 'https://example.org/a'}], 'link': 'https://www.investedia.com/story.html?id=x', 'ref': 'x'}
    c.update(kw)
    return c


def test_holidays_and_dst():
    xmas = [s['slot'] for s in schedule.slots_for(dt.date(2026, 12, 25))]
    assert 'us_open' not in xmas and 'europe_open' not in xmas
    thanks = [s['slot'] for s in schedule.slots_for(dt.date(2026, 11, 26))]
    assert 'us_open' not in thanks and 'europe_open' in thanks
    summer = {s['slot']: s['at'] for s in schedule.slots_for(dt.date(2026, 7, 1))}
    winter = {s['slot']: s['at'] for s in schedule.slots_for(dt.date(2026, 12, 2))}
    assert summer['us_open'].hour == 13 and winter['us_open'].hour == 14  # 09:45 New York in EDT vs EST
    assert [s['slot'] for s in schedule.slots_for(dt.date(2026, 12, 5))] == ['weekend_insight', 'weekend_review']


def test_caption_fits_and_keeps_source():
    c = art(summary='word ' * 200)
    t = captions.caption(c)
    assert len(t.replace(c['link'], 'x' * 23)) <= 280 and 'Source: KNBS' in t


def test_invented_number_blocked():
    c = art()
    assert validate.validate(c, captions.caption(c)) == []
    assert any('numbers not in the source data' in e for e in validate.validate(c, 'Kenya inflation 7.9%'))


def test_blocked_source_and_advice():
    c = art(sources=[{'name': 'Yahoo Finance', 'url': 'https://x'}])
    assert any('redistribution' in e for e in validate.validate(c, 'x'))
    assert any('advice' in e for e in validate.validate(art(), 'Buy Kenyan bonds now'))


def test_dedupe():
    a = art()
    assert dedupe.is_duplicate(a, [dict(a, id='old')])
    assert dedupe.is_duplicate(art(ref='y', headline='Kenya inflation eases to 4.1% in November, data show'), [dict(a, id='old')])
    assert not dedupe.is_duplicate(art(ref='z', headline='Chile copper output rises'), [a])


def test_diversity_penalty():
    s1, _ = scoring.score(art(), dt.datetime(2026, 12, 1, 9, tzinfo=UTC), {})
    s2, _ = scoring.score(art(), dt.datetime(2026, 12, 1, 9, tzinfo=UTC), {'af': 2})
    assert s2 < s1


def test_buffer_guards(monkeypatch, tmp_path):
    monkeypatch.setenv('INVESTEDIA_BUFFER', 'secret-value-123')
    assert 'secret-value-123' not in _redact('error secret-value-123')
    b = Buffer()
    with pytest.raises(BufferError, match='not approved'):
        b.create_post({'status': 'suggested', 'text': 'x', 'due_at': 'x'}, 'ch')
    with pytest.raises(BufferError, match='live scheduling is off'):
        b.create_post({'status': 'approved', 'text': 'x', 'due_at': 'x'}, 'ch', as_draft=False)
