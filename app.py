"""Local training demo. Do not expose this unauthenticated web server."""
import argparse
import json
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from seatqueue import apply, create_session, initialize

PAGE=Path(__file__).with_name("dashboard.html")

def service(db_path):
    class Handler(BaseHTTPRequestHandler):
        def reply(self, code, data, type_="application/json"):
            raw=json.dumps(data,ensure_ascii=False).encode() if type_=="application/json" else data
            self.send_response(code)
            self.send_header("Content-Type",type_+"; charset=utf-8")
            self.send_header("Content-Length",str(len(raw)))
            self.send_header("Cache-Control","no-store")
            self.end_headers()
            self.wfile.write(raw)
        def do_GET(self):
            if self.path=="/":
                self.reply(200,PAGE.read_bytes(),"text/html")
                return
            if self.path!="/state":
                self.reply(404,{"error":"not found"})
                return
            with closing(sqlite3.connect(db_path)) as db, db:
                db.row_factory=sqlite3.Row
                db.execute("BEGIN")
                rows=lambda q: [dict(x) for x in db.execute(q)]
                self.reply(200,{"sessions":rows("SELECT id,capacity FROM sessions ORDER BY id"),
                    "seats":rows("SELECT session_id,participant,state FROM seats ORDER BY seq"),
                    "events":rows("SELECT * FROM outbox ORDER BY event_id DESC LIMIT 12")})
        def do_POST(self):
            if self.path!="/command":
                self.reply(404,{"error":"not found"})
                return
            if self.headers.get_content_type()!="application/json":
                self.reply(415,{"error":"application/json required"})
                return
            try:
                num=int(self.headers.get("Content-Length","0"))
                if not 0 < num <= 4096:
                    self.reply(413,{"error":"invalid body size"})
                    return
                msg=json.loads(self.rfile.read(num))
                if not isinstance(msg,dict) or set(msg)!={"id","action","session","participant"}:
                    raise ValueError("invalid request")
                if any(not isinstance(v,str) or not 1<=len(v)<=160 for v in msg.values()):
                    raise ValueError("invalid value")
                result=apply(db_path,msg["id"],msg["action"],msg["session"],msg["participant"])
                self.reply(200,result)
            except KeyError:
                self.reply(404,{"error":"unknown session"})
            except ValueError as exc:
                reason="command conflict" if str(exc).startswith("idempotency key reused") else "invalid command"
                self.reply(409 if reason=="command conflict" else 400,{"error":reason})
    return Handler

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--database",type=Path,default=Path("demo.sqlite"))
    p.add_argument("--port",type=int,default=8090)
    args=p.parse_args()
    initialize(args.database)
    for ident,cap in (("A2",2),("B1",3),("B2",4)):
        try:
            create_session(args.database,ident,cap)
        except sqlite3.IntegrityError:
            pass
    with ThreadingHTTPServer(("127.0.0.1",args.port),service(args.database)) as listener:
        print(f"http://127.0.0.1:{listener.server_port}",flush=True)
        listener.serve_forever()

