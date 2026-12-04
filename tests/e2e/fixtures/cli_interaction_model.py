"""Serve the Claude questionnaire fixture on port 9000.

Point the candidate's ANTHROPIC_BASE_URL at this service on its private
network and set ANTHROPIC_API_KEY to a fixture value. The CLI interaction
journey selects the bundled gateway route ``anthropic/claude-cli-flash``.
"""
import itertools
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODEL = "claude-cli-flash"
FIRST = "toolu_CliFormFirst"
SECOND = "toolu_CliFormSecond"
CLOSED = "toolu_CliFormClosed"
messages = itertools.count(1)


def option(label):
    return {"label": label, "description": "Select " + label}


def ask(tool_id, questions):
    return {"type": "tool_use", "id": tool_id, "name": "AskUserQuestion", "input": {"questions": questions}}


def choose(body):
    entries = [part for message in body.get("messages", []) for part in
               ([{"type": "text", "text": message["content"]}] if isinstance(message["content"], str)
                else message["content"])]
    trigger = next((part["text"] for part in reversed(entries)
                    if part.get("type") == "text" and "CLI_INTERACTION_" in part.get("text", "")), "")
    results = {part.get("tool_use_id"): part for part in entries if part.get("type") == "tool_result"}
    if "CLI_INTERACTION_CLOSE" in trigger and CLOSED not in results:
        content = ask(CLOSED, [{"question": "Should this question be closed?", "header": "Close",
                                "multiSelect": False, "options": [option("YES"), option("NO")]}])
    elif "CLI_INTERACTION_FIRST" in trigger and FIRST not in results:
        content = ask(FIRST, [
            {"question": "Which colors should I keep?", "header": "Colors", "multiSelect": True,
             "options": [option("RED"), option("BLUE"), option("GREEN")]},
            {"question": "Which shape should I use?", "header": "Shape", "multiSelect": False,
             "options": [option("CIRCLE"), option("SQUARE")]},
            {"question": "Which size should I use?", "header": "Size", "multiSelect": False,
             "options": [option("SMALL"), option("LARGE")]},
            {"question": "Which finish should I use?", "header": "Finish", "multiSelect": False,
             "options": [option("MATTE"), option("GLOSSY")]},
        ])
    elif "CLI_INTERACTION_FIRST" in trigger and SECOND not in results:
        supplied = json.dumps(results[FIRST])
        if not all(fragment in supplied for fragment in ("RED", "BLUE", "SQUARE", "LARGE", "MATTE")):
            return {"type": "text", "text": "CLI_FIRST_ANSWER_MISSING"}
        content = ask(SECOND, [{"question": "Is the selection confirmed?", "header": "Confirm",
                                "multiSelect": False, "options": [option("YES"), option("NO")]}])
    elif "CLI_INTERACTION_FIRST" in trigger:
        supplied = json.dumps(results[SECOND])
        content = {"type": "text", "text": "CLI_QUESTION_DONE" if "YES" in supplied else "CLI_CONFIRMATION_MISSING"}
    else:
        content = {"type": "text", "text": "fixture"}
    return content


class ModelServer(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def reply(self, data, content_type="application/json"):
        encoded = data.encode()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self):
        self.reply(json.dumps({"data": [{"id": MODEL, "type": "model", "display_name": MODEL}],
                               "has_more": False}))

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.split("?")[0].endswith("/count_tokens"):
            self.reply(json.dumps({"input_tokens": 20}))
            return
        content = choose(body)
        tool = content["type"] == "tool_use"
        reason = "tool_use" if tool else "end_turn"
        message = {"id": f"msg_cli{next(messages)}", "type": "message", "role": "assistant",
                   "model": body.get("model", MODEL), "content": [content], "stop_reason": reason,
                   "stop_sequence": None, "usage": {"input_tokens": 20, "output_tokens": 12}}
        print("model reply", content.get("id", content.get("text")), flush=True)
        if not body.get("stream"):
            self.reply(json.dumps(message))
            return
        start = {**message, "content": [], "stop_reason": None,
                 "usage": {"input_tokens": 20, "output_tokens": 0}}
        block = {**content, "input": {}} if tool else {"type": "text", "text": ""}
        delta = ({"type": "input_json_delta", "partial_json": json.dumps(content["input"])}
                 if tool else {"type": "text_delta", "text": content["text"]})
        frames = [
            {"type": "message_start", "message": start},
            {"type": "content_block_start", "index": 0, "content_block": block},
            {"type": "content_block_delta", "index": 0, "delta": delta},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": reason, "stop_sequence": None},
             "usage": {"output_tokens": 12}},
            {"type": "message_stop"},
        ]
        self.reply("".join("event: " + frame["type"] + "\ndata: " + json.dumps(frame) + "\n\n"
                           for frame in frames), "text/event-stream")


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 9000), ModelServer).serve_forever()
