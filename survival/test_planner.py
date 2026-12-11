import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
import unittest

from .planner import MilestonePlanner


class PlannerContract(unittest.TestCase):
    def test_fixed_model_selects_existing_candidate(self):
        requests = []
        class Endpoint(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"choices":[{"message":{"content":"{\\"index\\":1}"}}],"model":"fixed-small","usage":{"total_tokens":20}}')
            def log_message(self,*args):
                pass
        with HTTPServer(("127.0.0.1",0), Endpoint) as srv:
            thread=Thread(target=srv.handle_request,daemon=True)
            thread.start()
            planner=MilestonePlanner("fixed-small",f"http://127.0.0.1:{srv.server_port}/v1")
            chosen=planner.choose(dict(goal="dragon",candidates=["wood","food"],inventory={}))
            thread.join(2)
        self.assertEqual(chosen,"food")
        self.assertEqual(requests[0]["model"],"fixed-small")
        self.assertEqual(planner.requests[0]["usage"]["total_tokens"],20)
