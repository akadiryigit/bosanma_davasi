"""A scripted stand-in for openai.AsyncOpenAI, enough for the agent loop.

Each scripted reply is a list of output items; function_call items make the
loop run tools and call again, a message item ends the turn.
"""
import copy
import json
from types import SimpleNamespace


class Item(SimpleNamespace):
    def to_dict(self):
        return copy.deepcopy(dict(vars(self)))


def text(t):
    return Item(type="message", role="assistant", id="msg_1", status="completed",
                content=[{"type": "output_text", "text": t, "annotations": []}])


def tool(name, args, id="call_1"):
    # parsed_arguments mimics the SDK stream helper, which the agent must strip before replay
    return Item(type="function_call", id=f"fc_{id}", call_id=id, name=name, arguments=json.dumps(args),
                status="completed", parsed_arguments=None)


def refusal(t="Bunu yapamam."):
    return Item(type="message", role="assistant", id="msg_r", status="completed",
                content=[{"type": "refusal", "refusal": t}])


def response(items, model="gpt-6.1-sol", status="completed", usage=None, incomplete=None):
    usage = usage or {"input_tokens": 6000, "input_tokens_details": {"cached_tokens": 5000, "cache_write_tokens": 0},
                      "output_tokens": 200, "output_tokens_details": {"reasoning_tokens": 50}}
    out_text = "".join(p["text"] for i in items if i.type == "message" for p in i.content if p["type"] == "output_text")
    return SimpleNamespace(output=items, output_text=out_text, model=model, status=status, usage=usage,
                           incomplete_details=SimpleNamespace(reason=incomplete) if incomplete else None, error=None)


class Boom(SimpleNamespace):
    """A stream that sends some text, then fails like a mid-stream server error."""

    def __init__(self, partial, error):
        super().__init__(partial=partial, error=error)


class _Stream:
    def __init__(self, reply):
        self.reply = reply

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def __aiter__(self):
        async def gen():
            if isinstance(self.reply, Boom):
                yield SimpleNamespace(type="response.output_text.delta", delta=self.reply.partial)
                raise self.reply.error
            for item in self.reply.output:
                if item.type == "message":
                    for part in item.content:
                        if part["type"] == "output_text":
                            yield SimpleNamespace(type="response.output_text.delta", delta=part["text"])
        return gen()

    async def get_final_response(self):
        return self.reply


class _Responses:
    def __init__(self, owner):
        self.owner = owner

    def stream(self, **kwargs):
        # snapshot: the agent keeps appending to the same history list
        self.owner.stream_calls.append({**kwargs, "input": copy.deepcopy(kwargs["input"])})
        return _Stream(self.owner.replies.pop(0))

    async def create(self, **kwargs):
        """Router and cache judge: answer from the scripted JSON verdicts."""
        self.owner.create_calls.append(kwargs)
        verdict = self.owner.verdicts.pop(0)
        if isinstance(verdict, Exception):
            raise verdict
        return response([text(json.dumps(verdict))], model=kwargs["model"],
                        usage={"input_tokens": 300, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 30})


class FakeClient:
    def __init__(self, replies=(), verdicts=()):
        self.replies = list(replies)
        self.verdicts = list(verdicts)
        self.stream_calls = []
        self.create_calls = []
        self.responses = _Responses(self)
