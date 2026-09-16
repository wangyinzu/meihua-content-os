"""One durable cloud scheduler cycle; never enables real publishing."""
import argparse
import json
import os
from pathlib import Path
from datetime import datetime,timezone
from pipeline import Runtime
from runner import tick
from production_entry import preflight


def cycle(root, initialize=False):
    preflight(root)
    app=Runtime(root)
    try:
        app.config.update(ai_enabled=True,publishing_disabled=True,autonomy='human_approval')
        app.config_path.write_text(json.dumps(app.config,ensure_ascii=False,indent=2),encoding='utf-8')
        if initialize:app.pause(False)
        result=tick(app,datetime.now(timezone.utc))
        result['real_publication_disabled']=True
        state=app.root/'ai_runtime_status.json'
        result['ai_runtime']=json.loads(state.read_text(encoding='utf-8')) if state.exists() else {'mode':'paused_or_live_configuration'}
        (app.root/'cloud_run.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
        # No project content or source material in the provider's job summary.
        summary=os.environ.get('GITHUB_STEP_SUMMARY')
        if summary:
            with open(summary,'a',encoding='utf-8') as out:
                out.write('## 美华建设 Content OS\n\nProduction 准备任务完成；真实发布关闭。AI状态及详细台账见私有制品。\n')
        return result
    finally:app.close()


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True);p.add_argument('--initialize',action='store_true');args=p.parse_args()
    cycle(args.root,args.initialize)
