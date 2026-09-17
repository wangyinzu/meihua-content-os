"""Measured architecture-source registry. No source bypasses normal collection gates."""

REGISTRY_VERSION='2026-09-17-v1'

SOURCES=[
    {'id':'sasaki','name':'Sasaki','kind':'studio','entry_url':'https://www.sasaki.com/projects/',
     'status':'active','projects_discovered':6,'samples':3,'average_effective_images':9.67,'nine_image_rate':0.667},
    {'id':'gensler','name':'Gensler','kind':'studio','entry_url':'https://www.gensler.com/projects',
     'status':'active','projects_discovered':12,'samples':3,'average_effective_images':9.67,'nine_image_rate':0.667},
    {'id':'mvrdv','name':'MVRDV','kind':'studio','entry_url':'https://www.mvrdv.com/projects',
     'status':'observe','projects_discovered':12,'samples':1,'average_effective_images':2.0,'nine_image_rate':0.0},
    {'id':'snohetta','name':'Snøhetta','kind':'studio','entry_url':'https://www.snohetta.com/projects',
     'status':'observe','projects_discovered':12,'samples':1,'average_effective_images':0.0,'nine_image_rate':0.0},
    {'id':'kkaa','name':'Kengo Kuma and Associates','kind':'studio','entry_url':'https://kkaa.co.jp/en/project/',
     'status':'observe','projects_discovered':12,'samples':1,'average_effective_images':1.0,'nine_image_rate':0.0},
    {'id':'woods-bagot','name':'Woods Bagot','kind':'studio','entry_url':'https://www.woodsbagot.com/projects/',
     'status':'observe','projects_discovered':12,'samples':1,'average_effective_images':0.0,'nine_image_rate':0.0},
    {'id':'neri-hu','name':'Neri&Hu','kind':'studio','entry_url':'https://www.neriandhu.com/en/works',
     'status':'observe','projects_discovered':12,'samples':1,'average_effective_images':0.0,'nine_image_rate':0.0},
    {'id':'the-plan','name':'The Plan','kind':'media','entry_url':'https://www.theplan.it/eng/architecture',
     'status':'rejected_access','projects_discovered':0,'samples':0,'average_effective_images':0.0,'nine_image_rate':0.0,'reason':'robots_or_http_403'},
    {'id':'architonic','name':'Architonic','kind':'platform','entry_url':'https://www.architonic.com/en/projects',
     'status':'rejected_discovery','projects_discovered':0,'samples':0,'average_effective_images':0.0,'nine_image_rate':0.0,'reason':'no_public_project_links'},
    {'id':'behance','name':'Behance Architecture','kind':'platform','entry_url':'https://www.behance.net/galleries/architecture',
     'status':'rejected_discovery','projects_discovered':12,'samples':1,'average_effective_images':0.0,'nine_image_rate':0.0,'reason':'category_links_not_project_pages'},
]

def active_source_urls():
    return [source['entry_url'] for source in SOURCES if source['status']=='active']

