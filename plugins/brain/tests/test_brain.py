"""The brain plugin driven over its stdio protocol; the test driver answers its llm.chat requests."""

import json
import shutil
import subprocess
import sys
import tempfile
import threading
import tomllib
import unittest
from pathlib import Path

BRAIN = Path(__file__).resolve().parent.parent / "src" / "main.py"
FLOW = {"params": {}, "steps": [{"plugin": "dev.dock.dm", "command": "dm", "inputs": {"url": "http://x", "dir": "{work}"}}]}


def ok(content):
    """An llm.chat result."""
    return {"result": {"content": content, "done_reason": "stop", "prompt_tokens": 10, "answer_tokens": 5}}


def refusal(message, code=-32000):
    return {"error": {"code": code, "message": message}}


class Llm:
    """Answers the plugin's llm.chat requests with `reply` ({"block": True}: never)."""

    def __init__(self, reply):
        self.requests: list[dict] = []
        self.reply = reply
        self.cond = threading.Condition()

    def reply_to(self, params):
        with self.cond:
            self.requests.append(params)
            self.cond.notify_all()
        return None if self.reply.get("block") else self.reply

    def wait_for_request(self):
        with self.cond:
            if not self.cond.wait_for(lambda: self.requests, 30):
                raise AssertionError("no llm.chat request")


class Brain(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="dock-brain-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.catalog = self.dir / "catalog.json"
        self.catalog.write_text(json.dumps({"plugins": [{"id": "dev.dock.dm", "commands": []}]}), encoding="utf-8")
        self.msgs: list[dict] = []
        self.cond = threading.Condition()
        self.procs: list[subprocess.Popen] = []

    def tearDown(self):
        for p in self.procs:
            p.kill()
            p.wait()

    def llm(self, reply) -> Llm:
        return Llm(reply)

    def start(self, llm):
        p = subprocess.Popen([sys.executable, str(BRAIN)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
        self.procs.append(p)
        threading.Thread(target=self.pump, args=(p, llm), daemon=True).start()
        return p

    def pump(self, p, llm):
        for line in p.stdout:
            msg = json.loads(line) if line.startswith("{") else None
            if msg and msg.get("method") == "llm.chat":
                reply = llm.reply_to(msg["params"])
                if reply is not None:
                    self.send(p, id=msg["id"], **reply)
                continue
            with self.cond:
                self.msgs.append(msg or {})
                self.cond.notify_all()
        with self.cond:
            self.msgs.append({"eof": True})
            self.cond.notify_all()

    @staticmethod
    def send(p, **msg):
        try:
            p.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
            p.stdin.flush()
        except OSError:
            pass

    def answers(self, ident=2):
        """Waits for the answer with `ident` (or the end of output) and returns the answers by id."""
        with self.cond:
            self.cond.wait_for(lambda: any(m.get("id") == ident or m.get("eof") for m in self.msgs), 30)
            return {m["id"]: m for m in self.msgs if "id" in m}

    def begin(self, llm, inputs=None):
        p = self.start(llm)
        inputs = {"prompt": "get x", "catalog": str(self.catalog)} if inputs is None else inputs
        self.send(p, id=1, method="initialize", params={})
        self.send(p, id=2, method="invoke", params={"command": "plan", "args": [], "cwd": "/", "inputs": inputs})
        return p

    def invoke(self, llm, inputs=None):
        """Returns (the invoke answer, the notifications seen before it)."""
        p = self.begin(llm, inputs)
        self.send(p, id=3, method="shutdown", params={})
        self.answers(3)
        p.communicate(timeout=30)
        return self.answers()[2], [m for m in self.msgs if "method" in m]

    def said(self, notes):
        return " ".join(json.dumps(n["params"]) for n in notes)

    def test_success_answers_with_the_flow_and_asks_llm_chat_with_the_flow_schema_the_catalog_and_the_prompt(self):
        m = self.llm(ok(json.dumps(FLOW)))
        answer, _ = self.invoke(m)
        self.assertEqual(answer["result"], {"exit_code": 0, "outputs": {}, "flow": FLOW})
        [req] = m.requests
        self.assertIn("steps", req["format"]["oneOf"][0]["properties"])
        self.assertEqual(req["format"]["oneOf"][1]["required"], ["template"])
        self.assertEqual(req["text"], "get x")
        self.assertIn("dev.dock.dm", req["system"])

    def test_the_model_is_told_a_not_installed_plugin_may_be_used(self):
        m = self.llm(ok(json.dumps(FLOW)))
        self.invoke(m)
        self.assertIn('"installed": false', m.requests[0]["system"])
        self.assertIn("dock installs it after the user approves", m.requests[0]["system"])

    def test_the_model_is_told_results_go_to_the_current_folder_and_work_is_scratch(self):
        # {work} is deleted after a successful run: a download put there is lost, and a step the request did not ask
        # for runs unseen with --yes
        m = self.llm(ok(json.dumps(FLOW)))
        self.invoke(m)
        system = m.requests[0]["system"]
        self.assertIn("deleted", system)
        self.assertIn("current folder", system)
        self.assertNotIn("must go into {work}", system)
        self.assertIn("Do not add steps", system)

    def test_a_template_answer_is_passed_through_and_the_prompt_has_the_template_rule(self):
        # catches: a template answer dropped or rewrapped, the rule missing so the model never picks a template
        answer = {"template": "reel", "params": {"topic": "baby story"}}
        m = self.llm(ok(json.dumps(answer)))
        got, _ = self.invoke(m)
        self.assertEqual(got["result"], {"exit_code": 0, "outputs": {}, "flow": answer})
        self.assertIn('"templates"', m.requests[0]["system"])
        self.assertIn('{"template": "<name>", "params"', m.requests[0]["system"])
        self.assertIn("every required param", m.requests[0]["system"])

    def test_a_malformed_template_answer_gives_no_flow(self):
        # catches: a template answer that is not {template: str, params?: object} reaching dock
        for bad in ({"template": 5}, {"template": "reel", "params": "x"}, {"template": ""}, {"template": "r", "steps": []}):
            with self.subTest(bad=bad):
                answer, notes = self.invoke(self.llm(ok(json.dumps(bad))))
                self.assertEqual(answer["result"], {"exit_code": 1})
                self.assertIn("template", self.said(notes))
                self.msgs.clear()

    def test_a_failed_model_call_gives_no_flow_and_logs_the_llm_message(self):
        answer, notes = self.invoke(self.llm(refusal("cannot reach Ollama at http://x")))
        self.assertEqual(answer["result"], {"exit_code": 1})
        self.assertIn("cannot reach Ollama at http://x", self.said(notes))

    def test_a_reply_that_is_not_json_gives_no_flow(self):
        answer, notes = self.invoke(self.llm(ok("sure, here is your flow")))
        self.assertEqual(answer["result"], {"exit_code": 1})
        self.assertIn("not JSON", self.said(notes))

    def test_an_unreadable_catalog_gives_no_flow(self):
        m = self.llm(ok(json.dumps(FLOW)))
        answer, _ = self.invoke(m, {"prompt": "x", "catalog": str(self.dir / "missing.json")})
        self.assertEqual(answer["result"], {"exit_code": 1})
        self.assertEqual(m.requests, [])

    def test_cancel_during_the_model_call_ends_with_32800(self):
        m = self.llm({"block": True})
        p = self.begin(m)
        m.wait_for_request()
        self.send(p, method="cancel", params={})
        self.send(p, id=3, method="shutdown", params={})
        self.assertEqual(self.answers()[2]["error"]["code"], -32800)

    def test_a_cancelled_llm_answer_or_stdin_closing_during_the_call_is_a_cancel(self):
        p = self.begin(self.llm(refusal("cancelled", -32800)))
        self.assertEqual(self.answers()[2]["error"]["code"], -32800)
        p.stdin.close()
        p.wait(timeout=10)
        self.msgs.clear()
        m = self.llm({"block": True})
        p = self.begin(m)
        m.wait_for_request()
        p.stdin.close()
        self.assertEqual(self.answers()[2]["error"]["code"], -32800)
        self.assertEqual(p.wait(timeout=10), 0)

    def test_messages_read_while_waiting_for_the_model_are_held_and_handled_in_order(self):
        # bug caught: ask_model drops (or answers early) a stray answer, an invoke or a shutdown read while it waits
        m = self.llm({"block": True})
        p = self.begin(m)
        m.wait_for_request()
        self.send(p, id="zzz", result={})
        self.send(p, id=4, method="invoke", params={"command": "nope", "inputs": {}})
        self.send(p, id=5, method="shutdown", params={})
        self.send(p, id="b1", **ok(json.dumps(FLOW)))
        got = self.answers(5)
        self.assertEqual(got[2]["result"]["flow"], FLOW)
        self.assertEqual(got[4]["error"]["code"], -32601)
        self.assertEqual([x["id"] for x in self.msgs if "id" in x], [1, 2, 4, 5])

    def test_a_cancel_with_nothing_running_is_ignored_and_the_next_invoke_works(self):
        # bug caught: a stale cancel kills the next invoke
        p = self.start(self.llm(ok(json.dumps(FLOW))))
        self.send(p, method="cancel", params={})
        self.send(p, id=2, method="invoke", params={"command": "plan", "inputs": {"prompt": "x", "catalog": str(self.catalog)}})
        self.assertEqual(self.answers()[2]["result"]["flow"], FLOW)

    def test_the_manifest_asks_for_llm_only(self):
        m = tomllib.loads((BRAIN.parent.parent / "plugin.toml").read_text(encoding="utf-8"))
        self.assertEqual(m["capabilities"]["permissions"], ["llm"])
        self.assertEqual(m["capabilities"].get("env", []), [])


if __name__ == "__main__":
    unittest.main()
