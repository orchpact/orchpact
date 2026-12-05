"""A loopback Chat Completions server with observable report dataflow. No external provider is contacted."""

import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from runpy import run_path
from threading import Thread


EXAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows/report-assistant"


class FixtureHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path != "/test/call-count":
            self.send_error(404)
            return
        body = json.dumps({"calls": len(self.server.calls)}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        envelope = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.messages.append(envelope["messages"])
        system, user = envelope["messages"]
        args = json.loads(user["content"])
        if "description" in args:
            stage = "author"
            result = self.server.author.invoke(prompt=system["content"], args=args)
        else:
            contract = json.loads(system["content"].rsplit("\n宿主输出契约\n", 1)[1].splitlines()[0])
            if contract["types"][contract["output_type"]]["record"] == {"points": "NonemptyText"}:
                stage = "outline"
                record = {"points": "提纲（模型生成）：" + args["topic"] + " · 事实、证据与风险"}
                if args["topic"].startswith("测试首次提纲格式错误/") and not any(
                    old_stage == "outline" and old_args.get("topic") == args["topic"]
                    for old_stage, _, old_args, _ in self.server.calls
                ):
                    record = {"wrong_field": "故意返回不符合契约的提纲"}
            elif contract["types"][contract["output_type"]]["record"] == {"items": "NonemptyText"}:
                if "note" in args:
                    stage = "correct-actions"
                    items = args["original"]
                    if "林青" in args["note"]:
                        items = items.replace("负责人：待定", "负责人：林青")
                else:
                    stage = "extract-actions"
                    owner = "林青" if "林青" in args["input"] else "待定"
                    items = f"整理回访记录｜负责人：周禾\n发送行动清单｜负责人：{owner}"
                record = {"items": items}
            elif "note" in args:
                stage = "revise"
                record = {"title": args["title"] + "（修订）", "body": args["body"] + "\n修改意见：" + args["note"]}
            else:
                stage = "draft"
                record = {"title": args["topic"] + "（初稿）", "body": args.get("outline", args["topic"]) + "\n" + args["material"]}
                if "将正文首行写成「证据摘要」" in system["content"]:
                    record["body"] = "证据摘要\n" + record["body"]
            if stage == "outline" and self.server.outline_text is not None:
                result = self.server.outline_text
            else:
                result = json.dumps(record, ensure_ascii=False)
        self.server.calls.append((stage, envelope["model"], args, result))
        body = json.dumps({"choices": [{"message": {"role": "assistant", "content": result}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _server(port):
    server = ThreadingHTTPServer(("127.0.0.1", port), FixtureHandler)
    server.author = run_path(str(EXAMPLE / "author_model.py"))["offline_author_model"]()
    server.calls = []
    server.messages = []
    server.outline_text = None
    server.endpoint = f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
    return server


@contextmanager
def report_model():
    with _server(0) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=0)
    with _server(parser.parse_args().port) as server:
        print(server.endpoint, flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
