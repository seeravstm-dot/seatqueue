import json
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib import request

import app
import seatqueue as s


class WebSmoke(unittest.TestCase):
    def test_booking_cancel_retry(self):
        with TemporaryDirectory() as root:
            db=Path(root)/'booking.db'
            s.initialize(db)
            s.create_session(db,'A2',1)
            with ThreadingHTTPServer(('127.0.0.1',0),app.service(db)) as server:
                worker=Thread(target=server.serve_forever,daemon=True)
                worker.start()
                prefix=f'http://127.0.0.1:{server.server_port}'
                def fetch(url, body=None):
                    req=request.Request(prefix+url,data=json.dumps(body).encode() if body else None,
                        headers={'Content-Type':'application/json'} if body else {})
                    with request.urlopen(req,timeout=3) as response:
                        return response.read().decode()
                def send(identifier, action, person):
                    return json.loads(fetch('/command',{'id':identifier,'action':action,'participant':person,'session':'A2'}))
                try:
                    self.assertIn('SeatQueue', fetch('/'))
                    self.assertEqual('booked',send('1','book','Alice')['state'])
                    self.assertEqual('waiting',send('2','book','Bob')['state'])
                    self.assertEqual('Bob',send('3','cancel','Alice')['promoted'])
                    self.assertEqual('Bob',send('3','cancel','Alice')['promoted'])
                    final=json.loads(fetch('/state'))
                    self.assertEqual(4,len(final['events']))
                    self.assertEqual(1,sum(r['state']=='booked' for r in final['seats']))
                finally:
                    server.shutdown()
                    worker.join()
                    # The request handler threads each hold a pooled
                    # connection; the temp directory cannot be removed while
                    # they are open.
                    s.close_all()

if __name__=='__main__':
    unittest.main()
