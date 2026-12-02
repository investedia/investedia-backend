"""Settings for the social pipeline. No secrets here: the Buffer key is read from the
environment variable INVESTEDIA_BUFFER at call time and never logged."""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_DIR = os.environ.get('SOCIAL_STATE_DIR', os.path.join(ROOT, 'data', 'social'))
SITE = 'https://www.investedia.com'

# Phase 1: X only. Other networks are described so adding them is configuration, not code.
NETWORKS = {
    'twitter':   {'enabled': True,  'text_limit': 280, 'url_len': 23, 'formats': ['landscape', 'square']},
    'linkedin':  {'enabled': False, 'text_limit': 3000, 'url_len': None, 'formats': ['landscape', 'square', 'carousel']},
    'instagram': {'enabled': False, 'text_limit': 2200, 'url_len': None, 'formats': ['square', 'portrait', 'reel']},
    'threads':   {'enabled': False, 'text_limit': 500, 'url_len': None, 'formats': ['square', 'landscape']},
    'tiktok':    {'enabled': False, 'text_limit': 2200, 'url_len': None, 'formats': ['reel']},
}

FORMATS = {'landscape': (1600, 900), 'square': (1080, 1080), 'portrait': (1080, 1350)}

# Buffer free plan (developers.buffer.com/guides/api-limits): 150 req/15 min, 600/24 h,
# 1,000 posts per channel per 30 days. We stay far below: hard caps here.
LIMITS = {'posts_per_day': 6, 'breaking_extra_per_day': 2, 'api_calls_per_run': 40,
          'min_minutes_between_posts': 45, 'posts_per_30_days': 240}

# Live publishing is OFF unless explicitly switched on. Even then, only approved drafts are sent.
LIVE = os.environ.get('SOCIAL_LIVE') == '1'
EMERGENCY_STOP_FILE = os.path.join(STATE_DIR, 'STOP')

REGIONS = {'na': 'North America', 'latam': 'Latin America', 'eu': 'Europe', 'me': 'Middle East',
           'af': 'Africa', 'asia': 'Asia-Pacific', 'oc': 'Asia-Pacific', 'global': 'Global'}
# Emerging/frontier regions get a scoring boost so coverage is not US/EU-only.
REGION_WEIGHT = {'af': 1.25, 'latam': 1.2, 'me': 1.15, 'asia': 1.1, 'oc': 1.05, 'eu': 1.0, 'na': 0.95, 'global': 1.0}

# Sources whose data may be redistributed in images (licence checked in SOURCE-LICENSING-AUDIT).
REDISTRIBUTABLE = {
    'ECB': 'ECB reference rates: reuse permitted with the source named',
    'World Bank': 'CC BY 4.0',
    'Global Energy Monitor': 'CC BY 4.0',
    'Wikipedia': 'CC BY-SA 4.0 (facts only, linked)',
    'Investedia': 'own content',
    'exchange-calendars': 'Apache-2.0 (session times)',
}
# Not allowed in social graphics until the owner decides (tracker #18, Yahoo remediation).
BLOCKED_SOURCES = {'Yahoo', 'Yahoo Finance'}
