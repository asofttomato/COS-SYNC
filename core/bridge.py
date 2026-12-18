"""One request per line over private stdin/stdout. No HTTP endpoint."""
import json
import sys
import time

import app_config as cfg
from control_service import Control


def dispatch(control, action, data):
    routes = {'state':control.state, 'logs':control.logs,
              'sync':lambda:control.sync(data.get('plan',''),data.get('preference','')),
              'schedule':lambda:control.schedule(data), 'startup':lambda:control.startup(data),
              'local':lambda:control.local(data), 'advanced':lambda:control.advanced(data),
              'test':lambda:control.check_cloud(data), 'cloud':lambda:control.check_cloud(data,True),
              'open':lambda:control.open_folder(data)}
    return routes[action]() if action in routes else control.manage(action,data)


if __name__ == '__main__':
    cfg.bootstrap(cfg.ROOT)
    control = Control(cfg.ROOT)
    for line in sys.stdin.buffer:
        try:
            req = json.loads(line.decode('utf-8-sig'))
            response = dispatch(control, req['action'], req.get('data') or {})
        except Exception as exc:
            message = str(exc)
            if getattr(exc,'winerror',None) in (33,36) or isinstance(exc, BlockingIOError):
                message = '本机正在同步，请等任务完成后再操作。'
            response = {'error':message}
            with (cfg.ROOT/'Logs/launcher.log').open('a',encoding='utf-8') as log:
                print(time.ctime(), message, file=log)
        print(json.dumps(response, ensure_ascii=True),flush=True)

