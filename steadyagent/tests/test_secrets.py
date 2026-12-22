"""Criterion 5: planted fake secrets never reach the file, and ordinary data is left alone."""

import itertools
import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from steadyagent import NOT_RECORDED, Marker, Recorder, RunRecord, load_run

FAKE = "FAKE-9f3k2-NOT-REAL"
REDACTED = Marker("redacted")

SENSITIVE = """
api_key apiKey X-Api-Key APIKEY OPENAI_API_KEY openaiApiKey api_keys Authorization
Proxy-Authorization access_token accessToken refresh_token token auth_token csrfToken id_token
accesstoken access_tokens password Password db_password userpassword password2 passwd pwd
passphrase client_secret clientSecret secret secrets AWS_SECRET_ACCESS_KEY private_key signing_key
cookie Cookie Set-Cookie cookies credentials credential auth basic_auth smtp_pass jwt bearer
user.password connection_string APIkey SSHkey DBpass PrivateKEY pass dbpass userpwd openai_key
OpenAIkey auth_header otp cvv HTTP_AUTHORIZATION authorization_code
passkey passKey pass_key PassPhrase hmac_key license_key licence_key consumer_key AZURE_STORAGE_KEY
github_pat
"""
ORDINARY = """
tokens input_tokens output_tokens max_tokens maxTokens total_tokens cached_tokens token_count
tokenCount token_limit token_usage tokens_used tokenizer author authors authority authenticated
key keys keyboard primary_key foreign_key sort_key monkey order_id amount secretary passenger
passed bypass compass password_length cookie_policy eos_token pad_token max_token session_id
passport requires_auth description name authorization_status authorization_url reauthorization
storage_key old_pass pattern github_path compass_key consumer_id license pin signature
first_pass APIauthor laptop adopt prompt_token input_token token_ids token_details token_logprobs
"""


def record_input(folder: Path, *values: object, **options: Any) -> tuple[RunRecord, bytes]:
    """Record each value as the output of one model call, in order."""
    with Recorder(folder / ".steadyagent", **options).run(task="t") as run:
        for value in values:
            with run.model_call(model="fake-1") as call:
                call.finish(output=value)
    record = load_run(run.path)
    assert record.complete
    return record, run.path.read_bytes()


@pytest.mark.parametrize("name", SENSITIVE.split())
def test_c05_values_under_sensitive_names_are_hidden(tmp_path: Path, name: str) -> None:
    header = f"{name}: Bearer {FAKE}"
    shapes: list[object] = [
        {name: FAKE},
        {"a": [{"b": {name: {"deep": [FAKE]}}}]},
        json.dumps({"a": [{name: FAKE}]}),
        json.dumps({"body": json.dumps({name: FAKE})}),
        [[name, FAKE], ["Accept", "x"]],
        [(name, FAKE)],
        {"name": name, "value": FAKE},
        {"Key": name, "Value": FAKE},
        f"POST /\r\n{header}\r\nHost: shop.example",
        f"GET /?a=1&{name}={FAKE}&b=2",
        f"failed for {{'{name}': '{FAKE}', 'a': 1}}",
        {1: "not a json dict", name: FAKE},
        {name.encode(): FAKE.encode()},
        {f"/login?{name}={FAKE}": 1},
    ]
    for index, shape in enumerate(shapes):
        record, raw = record_input(tmp_path, shape)
        assert FAKE.encode() not in raw, shape
        if index not in (11, 12):  # these two are stored as a "dict" marker, which hides everything
            assert record.redactions or record.markers, shape


@pytest.mark.parametrize("name", ORDINARY.split())
def test_c05_ordinary_names_are_not_treated_as_secret(tmp_path: Path, name: str) -> None:
    values = [
        {name: "visible-value-1"},
        json.dumps({name: "visible-value-2"}),
        [name, "visible-value-3"],
        f"{name}: visible-value-4",
        {"name": name, "value": 5},
    ]
    record, _ = record_input(tmp_path, *values)
    assert [call.output for call in record.model_calls] == values
    assert record.redactions == ()


def test_c05_secrets_in_every_place_a_value_can_be_given(tmp_path: Path) -> None:
    recorder = Recorder(tmp_path)
    places = [f"FAKE-{number:02}-NOT-REAL" for number in range(12)]
    supply = iter(places)

    @recorder.tool
    def log_in(user: str, password: str, *, options: dict[str, str]) -> dict[str, str]:
        return {"session_token": next(supply)}

    with recorder.run(
        task=json.dumps({"api_key": next(supply)}),
        task_id="password=" + next(supply),
        agent_version='{"secret": "' + next(supply) + '"}',
        input={"messages": [{"headers": [["Authorization", next(supply)]]}]},
        metadata={"token": next(supply)},
    ) as run:
        log_in("alice", next(supply), options={"apiKey": next(supply)})
        with pytest.raises(TypeError):
            log_in(passwrod="x", password=next(supply))  # type: ignore[call-arg]
        with run.model_call(model="fake-1", input={"cookie": next(supply)}) as call:
            call.finish(output=json.dumps([{"client_secret": next(supply)}]))
        run.finish(outcome="success", output={"passphrase": next(supply)})
    assert next(supply, None) is None
    raw = run.path.read_bytes().decode()
    assert [secret for secret in places if secret in raw] == []
    record = load_run(run.path)
    assert record.complete
    assert record.tool_calls[0].arguments == {
        "user": "alice",
        "password": REDACTED,
        "options": {"apiKey": REDACTED},
    }
    assert record.tool_calls[0].result == {"session_token": REDACTED}
    assert record.task_id is record.agent_version is NOT_RECORDED
    assert len(record.redactions) == 10


@pytest.mark.parametrize(
    "first",
    [
        {"password": FAKE},
        {"Authorization": f"Bearer {FAKE}"},
        {"credentials": {"user": "x", "value": [FAKE]}},
        json.dumps({"token": FAKE}),
        json.dumps({"n": 1})[:-1] + f', "token": "{FAKE}", "token": "short"}}',
        f"Authorization: Bearer {FAKE}",
        [("password", FAKE)],
        ("Authorization", FAKE),
        [b"X-Api-Key", FAKE.encode()],
        {"password": f"  {FAKE}\n"},
        f'Authorization: Token token="{FAKE}"',
        {"Authorization": f'OAuth oauth_token="{FAKE}"'},
        {2: 1, "password": FAKE},
        {"password": FAKE.encode()},
    ],
    ids=str,
)
def test_c05_a_caught_secret_is_hidden_later_in_the_same_run(tmp_path: Path, first: object) -> None:
    later = [FAKE, f"the value is {FAKE}, ok", {FAKE: 1}, [{"a": FAKE}], json.dumps([FAKE])]
    record, raw = record_input(tmp_path, first, *later)
    assert FAKE.encode() not in raw
    outputs = [call.output for call in record.model_calls]
    assert outputs[1:4] == [REDACTED, "the value is [REDACTED], ok", {"[REDACTED]": 1}]
    assert len(record.redactions) >= 5


def test_c05_a_secret_seen_beside_its_name_in_the_same_event_is_hidden(tmp_path: Path) -> None:
    record, raw = record_input(tmp_path, {"note": f"use {FAKE}", "password": FAKE})
    assert FAKE.encode() not in raw
    assert record.model_calls[0].output["note"] == "use [REDACTED]"


def test_c05_secrets_that_are_numbers_need_escaping_or_overlap(tmp_path: Path) -> None:
    quoted = 'FAKE"quote\\and/slash\u00e9'
    first = {
        "password": 1234567890,
        "secret": quoted,
        "token": ["FAKE-long-secret", "FAKE-long-secret-and-tail", "tail-more-FAKE"],
    }
    record, raw = record_input(
        tmp_path,
        first,
        {"n": 1234567890, "text": "n=1234567890"},
        "body " + json.dumps({"x": quoted}),
        "a FAKE-long-secret-and-tail-more-FAKE b",
    )
    outputs = [call.output for call in record.model_calls]
    assert outputs[1] == {"n": REDACTED, "text": "n=[REDACTED]"}
    assert outputs[2] == 'body {"x": "[REDACTED]"}'
    assert outputs[3] == "a [REDACTED] b"
    assert b"1234567890" not in raw


def test_c05_short_values_are_hidden_but_not_searched_for(tmp_path: Path) -> None:
    record, _ = record_input(tmp_path, {"password": "1234567"}, "call 1234567 now")
    assert [c.output for c in record.model_calls] == [{"password": REDACTED}, "call 1234567 now"]


def test_c05_two_secret_keys_do_not_overwrite_each_other(tmp_path: Path) -> None:
    record, _ = record_input(
        tmp_path,
        {"token": "FAKE-one-one"},
        {"token": "FAKE-two-two"},
        {"FAKE-one-one": 1, "FAKE-two-two": 2},
    )
    assert sorted(record.model_calls[2].output.values()) == [1, 2]


def test_c05_memory_does_not_leak_into_the_next_run(tmp_path: Path) -> None:
    record_input(tmp_path, {"password": "ordinary words"})
    record, _ = record_input(tmp_path, "ordinary words")
    assert record.model_calls[0].output == "ordinary words"


def test_c05_a_failing_cleaning_function_leaves_a_marker(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def clean(value: Any) -> Any:
        raise ValueError(value)

    recorder = Recorder(tmp_path, clean=clean)

    @recorder.tool
    def echo(text: str) -> str:
        return text

    with recorder.run(task=FAKE, input=FAKE, metadata=[FAKE]) as run:
        assert echo(FAKE) == FAKE
        run.finish(outcome="success", output=FAKE)
    assert FAKE.encode() not in run.path.read_bytes()
    record = load_run(run.path)
    assert record.task == Marker("cleaning_failed", "str")
    assert record.tool_calls[0].arguments == Marker("cleaning_failed", "dict")
    assert record.outcome == "success"
    assert len(record.markers) == 6
    errors = capsys.readouterr().err
    assert errors.count("cleaning") == 1 and FAKE not in errors


def test_c05_the_cleaning_function_works_on_a_copy_after_redaction(tmp_path: Path) -> None:
    seen: list[Any] = []

    def clean(value: Any) -> Any:
        seen.append(value)
        if isinstance(value, dict):
            value["card"] = "**** " + value["card"][-4:]
            value |= {"password": "put-back-by-mistake"}
        return value

    original = {"card": "4000 1234", "password": FAKE}
    record, raw = record_input(tmp_path, original, clean=clean)
    assert original == {"card": "4000 1234", "password": FAKE}
    assert FAKE not in str(seen)
    assert b"put-back" not in raw
    assert record.model_calls[0].output == {"card": "**** 1234", "password": REDACTED}


def test_c05_odd_results_of_the_cleaning_function_are_stored_safely(tmp_path: Path) -> None:
    replies: list[Callable[[Any], Any]] = [lambda _: object(), lambda _: b"x", lambda _: None]
    expected = [Marker("not_json", "object"), Marker("not_json", "bytes"), None]
    for clean, value in zip(replies, expected, strict=True):
        record, _ = record_input(tmp_path, "x", clean=clean)
        assert record.model_calls[0].output == value


def test_c05_a_secret_caught_by_one_thread_is_hidden_in_all_later_events(tmp_path: Path) -> None:
    """File order decides what "later" means, whichever thread copied its value first."""
    for number in range(50):
        secret = f"FAKE-{number:03}-NOT-REAL"
        with Recorder(tmp_path).run(task="t") as run:
            barrier = threading.Barrier(5)

            def write(value: object, barrier: threading.Barrier = barrier, run: Any = run) -> None:
                barrier.wait()
                with run.model_call(model="m", input=value):
                    pass

            values: list[object] = [{"password": secret}, *[["pad"] * 50 + [secret]] * 4]
            threads = [threading.Thread(target=write, args=(value,)) for value in values]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        lines = run.path.read_bytes().splitlines()
        caught = next(i for i, line in enumerate(lines) if b'"password"' in line)
        assert not any(secret.encode() in line for line in lines[caught:])


@settings(max_examples=200, deadline=None)
@given(
    secret=st.text(st.characters(exclude_categories=()), min_size=8).filter(
        lambda text: text.strip() and "REDACTED" not in text
    ),
    before=st.text(),
    after=st.text(),
)
def test_c05_any_secret_text_is_hidden_when_it_appears_again(
    tmp_path_factory: pytest.TempPathFactory, secret: str, before: str, after: str
) -> None:
    folder = tmp_path_factory.getbasetemp() / "c05"
    again = before + secret + after
    record, _ = record_input(folder, {"password": secret}, again, {"k": [secret]})
    first, second, third = (call.output for call in record.model_calls)
    assert first == {"password": REDACTED}
    assert second == REDACTED if again == secret else secret not in second
    assert third == {"k": [REDACTED]}


def test_c05_json_text_that_cannot_be_parsed_is_still_searched(tmp_path: Path) -> None:
    deep = "[" * 100_000 + f'{{"api_key": "{FAKE}"}}'
    cut = json.dumps({"api_key": FAKE, "x": "y"})[:-5]
    escaped = "log: " + json.dumps(json.dumps({"api_key": FAKE}))
    _, raw = record_input(tmp_path, deep, cut, escaped)
    assert FAKE.encode() not in raw


def test_json_text_without_secrets_keeps_its_exact_form(tmp_path: Path) -> None:
    values = ['{ "a" :1.0, "a": 2 }', "[1, NaN]", '{"password_length": 8}', "not {json"]
    record, _ = record_input(tmp_path, *values)
    assert [call.output for call in record.model_calls] == values


def test_ordinary_words_near_a_name_are_not_searched_for_later(tmp_path: Path) -> None:
    schema = {"required": ["email"], "type": "object"}
    record, _ = record_input(tmp_path, "password: required", schema)
    assert record.model_calls[1].output == schema


@pytest.mark.parametrize(
    ("text", "stored"),
    [
        ('Authorization: Token token="%S"', "Authorization: [REDACTED]"),
        ('Authorization: Digest username="bob", response="%S"', "Authorization: [REDACTED]"),
        ('Proxy-Authorization: OAuth a="b", oauth_token="%S"\r\nHost: x', None),
        ('Cookie: a=b; theme="dark"; sid=%S\nHost: x', "Cookie: [REDACTED]\nHost: x"),
        ('Cookie: "a"; sid=%S', "Cookie: [REDACTED]"),
        ('Set-Cookie: sid="%S"; Path=/', "Set-Cookie: [REDACTED]"),
        ("curl -H 'Authorization: Token token=\"%S\"' https://x/a", None),
        ('curl -H "Authorization: Token token=\\"%S\\"" https://x/a', None),
        ('curl -H "Authorization: Basic %S==" https://x/a', None),
        ("curl -H 'Cookie: a=\"b\"; sid=%S' -d 'n=1' https://x/a", None),
        ('sent "Authorization: Digest username="bob", realm="", response="%S"" ok', None),
        ("{'Authorization': 'Token token=\"%S\"', 'n': 1}", None),
        ("{'Authorization': b'Token token=\"%S\"', 'n': 1}", None),
        ('log {\\"Cookie\\": \\"a=\\\\\\"b\\\\\\"; sid=%S\\", \\"n\\": 1}', None),
        ("HTTP_COOKIE=a=b; sid=%S", "HTTP_COOKIE=[REDACTED]"),
        ('"Authorization: Digest username = "bob", response="%S"" ok', None),
        ("'x'\nCookie: a=it's; sid=%S", "'x'\nCookie: [REDACTED]"),
    ],
)
def test_c05_whole_header_values_are_hidden_and_the_rest_is_kept(
    tmp_path: Path, text: str, stored: str | None
) -> None:
    record, raw = record_input(tmp_path, text.replace("%S", FAKE))
    output = record.model_calls[0].output
    assert FAKE.encode() not in raw
    assert stored is None or output == stored
    for kept in ("https://x/a", "-d 'n=1'", "Host: x", " ok", "'n': 1", '\\"n\\": 1'):
        assert (kept in output) == (kept in text)


def test_c05_json_text_that_python_refuses_at_first_is_still_read(tmp_path: Path) -> None:
    inner = json.dumps({"credentials": {"any": [FAKE]}})
    for text in ('{"n": ' + "1" * 5000 + f', "x": {inner}}}', "\ufeff" + inner):
        _, raw = record_input(tmp_path, text)
        assert FAKE.encode() not in raw


def test_c05_a_secret_under_a_repeated_json_key_is_hidden(tmp_path: Path) -> None:
    for text in (
        '{"a": {"password": "S"}, "a": 1}',
        '{"a": [{"b": "token=S"}], "a": {"a": 1, "a": 2}}',
        '{"password": "S", "password": 1}',
    ):
        _, raw = record_input(tmp_path, text.replace("S", FAKE), f"again {FAKE}")
        assert FAKE.encode() not in raw


def test_field_lists_are_not_taken_for_a_name_and_its_value(tmp_path: Path) -> None:
    schema = {
        "properties": {"customer_id": {"type": "string"}},
        "required": ["token", "customer_id"],
    }
    row = {"customer_id": "42", "note": "customer_id is 42"}
    record, _ = record_input(tmp_path, schema, ("password", "customer_id"), row)
    assert record.model_calls[0].output == schema
    assert record.model_calls[2].output == row
    assert record.redactions == ()


def test_parameter_names_stay_readable_whatever_was_caught(tmp_path: Path) -> None:
    """Parameter names come from the code, so they tell nothing about a caught value."""
    recorder = Recorder(tmp_path)

    @recorder.tool
    def log_in(password: str, **customer: str) -> None: ...

    with recorder.run(task="t", input={"secret": "password"}, metadata={"secret": FAKE}) as run:
        log_in("password", **{FAKE: "x", "name": "Ada"})
    assert load_run(run.path).tool_calls[0].arguments == {
        "password": REDACTED,
        "customer": {"[REDACTED]": "x", "name": "Ada"},
    }
    assert FAKE.encode() not in run.path.read_bytes()


def test_c05_many_secrets_that_start_alike_are_all_found(tmp_path: Path) -> None:
    secrets = [f"eyJhbGciOi-{number:04}-" + "x" * (number % 7) for number in range(600)]
    texts = [f"a{one}b{two}{one[:-1]}" for one, two in itertools.pairwise(secrets)]
    record, raw = record_input(tmp_path, {"tokens_seen": 1, "password": secrets}, texts, secrets)
    assert record.model_calls[2].output == [REDACTED] * 600
    for secret in secrets:
        assert secret.encode() not in raw


def test_the_cost_of_a_text_does_not_grow_with_the_number_of_secrets(tmp_path: Path) -> None:
    rows = [{"a": f"hello {number}", "b": "some words " * 20} for number in range(300)]

    def cost(secrets: int) -> int:
        recorder = Recorder(tmp_path)
        echo = recorder.tool(lambda row: None)
        times = []
        password = [f"FAKE-{number:06}-NOT-REAL" for number in range(secrets)]
        with recorder.run(task="t", input={"password": password}):
            for _ in range(5):
                begin = time.thread_time_ns()
                echo(rows)
                times.append(time.thread_time_ns() - begin)
        return min(times)

    # Eight times as many secrets. Checking them one by one would take about eight times as long.
    assert cost(8000) < 3 * cost(1000)


@pytest.mark.parametrize(
    ("text", "stored"),
    [
        ("DB_PASSWORD=Fk(%S\nA=1", "DB_PASSWORD=[REDACTED]\nA=1"),
        ("A=1\r\n  export DB_PASSWORD = Fk&, '%S'\r\nB=2", None),
        ("- API_KEY=a b;%S", "- API_KEY=[REDACTED]"),
        ("DB_PASSWORD=FAKE0(1 %S  # note", "DB_PASSWORD=[REDACTED]"),
        ("https://x/a?token=%S&page=2", "https://x/a?token=[REDACTED]&page=2"),
    ],
)
def test_c05_a_value_that_fills_its_line_is_hidden_to_the_end(
    tmp_path: Path, text: str, stored: str | None
) -> None:
    record, raw = record_input(tmp_path, text.replace("%S", FAKE))
    output = record.model_calls[0].output
    assert FAKE.encode() not in raw
    assert stored is None or output == stored
    assert ("B=2" in output) == ("B=2" in text)


def test_c05_the_first_word_of_a_line_that_was_hidden_is_hidden_later_too(tmp_path: Path) -> None:
    texts = [f"token={FAKE}&user=ada", f"password={FAKE}2 # from the vault"]
    record, raw = record_input(tmp_path, *texts, f"x {FAKE} y", f"x {FAKE}2 y")
    assert FAKE.encode() not in raw
    assert record.model_calls[2].output == "x [REDACTED] y"


BODY = "FAKEnotreal+/FAKEnotreal"


@pytest.mark.parametrize("kind", ["", "RSA ", "EC ", "OPENSSH ", "ENCRYPTED "])
@pytest.mark.parametrize("newline", ["\n", "\r\n", "\\n"])
def test_c05_private_key_blocks_are_hidden_wherever_they_appear(
    tmp_path: Path, kind: str, newline: str
) -> None:
    begin, end = f"-----BEGIN {kind}PRIVATE KEY-----", f"-----END {kind}PRIVATE KEY-----"
    block = newline.join([begin, BODY, BODY, end])
    record, raw = record_input(
        tmp_path,
        block,
        f"here{newline}{block}{newline}after",
        f"PRIVATE_KEY={block}{newline}A=1",
        {"file": [block]},
        json.dumps({"file": block}),
        newline.join([begin, BODY]),  # cut off
    )
    assert BODY.encode() not in raw
    assert record.model_calls[1].output == f"here{newline}[REDACTED]{newline}after"
    assert record.model_calls[3].output == {"file": ["[REDACTED]"]}


def test_public_keys_and_certificates_are_kept(tmp_path: Path) -> None:
    for kind in ("PUBLIC KEY", "CERTIFICATE"):
        block = f"-----BEGIN {kind}-----\n{BODY}\n-----END {kind}-----"
        assert record_input(tmp_path, block)[0].model_calls[0].output == block


def test_c05_a_secret_beside_its_name_inside_a_key_is_hidden(tmp_path: Path) -> None:
    keys = ["password=correcthorsebattery", "password=correcthorsestaple", "token=ab12cd", "n"]
    record, raw = record_input(tmp_path, {key: [1] for key in keys})
    assert b"correcthorse" not in raw and b"ab12cd" not in raw
    assert list(record.model_calls[0].output) == [
        "password=[REDACTED]",
        "password=[REDACTED] (2)",
        "token=[REDACTED]",
        "n",
    ]


def rising(unit: str) -> Callable[[int], str]:
    """The unit after one backslash, then after two, and so on."""
    return lambda size: "".join("\\" * n + unit for n in range(int((2 * size) ** 0.5)))


def again(unit: str, before: str = "", after: str = "") -> Callable[[int], str]:
    return lambda size: before + unit * (size // len(unit)) + after


SLOW: dict[str, Callable[[int], Any]] = {
    "quoted headers": again('"Authorization: Bearer x" '),
    "single quoted headers": again("'cookie: a=b', "),
    "parts of a header": again('a="b"; ', '"Cookie: '),
    "headers with parts": again('"Cookie: a="b" x" '),
    "parts left open": again("\"Cookie: a=\"b 'cookie: a='b "),
    "spaced parts": again('"Cookie: a = "b" x" '),
    "quoted values": again('token="x" '),
    "escaped quotes": again('token=\\\\"x" '),
    "rising escapes": rising('"token="x '),
    "rising escapes of headers": rising('"cookie: x '),
    "backslashes in a value": again("\\", 'token="'),
    "backslashes in a header": again("\\", '"Cookie: '),
    "backslashes after a name": again("\\", "token"),
    "names and backslashes": again("token\\\\\\"),
    "names with equals": again("cookie="),
    "one long name": again("token_", after="=x"),
    "dashes": again("token a-", after=":"),
    "capitals": again("A", after="token:"),
    "hints": again("pas", ":"),
    "spaces after a scheme": again(" ", "token=Bearer"),
    "schemes": again("token=Bearer "),
    "lines": again("\ntoken=x"),
    "blank lines": again("\n", 'token="'),
    "indents": again("  ", after="token=x"),
    "exports": again("export ", after="token=x"),
    "starts of key blocks": again("-----BEGIN "),
    "key blocks left open": again("-----BEGIN PRIVATE KEY-----"),
    "key blocks with half an end": again("-----BEGIN PRIVATE KEY-----x-----END "),
    "key blocks": again("-----BEGIN PRIVATE KEY-----x-----END PRIVATE KEY-----"),
    "broken JSON": again('["token",'),
    "repeated JSON keys": again("1,", '{"token":1,"a":' * 40 + "[", "1]" + ',"a":1}' * 40),
    "a scheme and spaces": lambda size: {"token": "Bearer" + " " * size + "x"},
    "a long key": lambda size: {"x a_" * (size // 4) + "authorization": 1},
    "words in a key": lambda size: {"token " * (size // 6) + "x": 1},
    "one repeating secret": lambda size: [{"token": "a" * (size // 2)}, "a" * size],
    "repeating secrets": lambda size: [
        {"token": ["a" * (size // 2), *(f"FAKE-{number:05}" for number in range(300))]},
        "a" * size,
    ],
}


@pytest.mark.parametrize("kind", SLOW)
def test_the_cost_of_hostile_text_grows_with_its_length_only(tmp_path: Path, kind: str) -> None:
    def cost(size: int) -> int:
        value = SLOW[kind](size)
        times = []
        for _ in range(3):
            begin = time.thread_time_ns()
            record_input(tmp_path, value)
            times.append(time.thread_time_ns() - begin)
        return min(times)

    # Eight times the text. A cost that grows with the square would be 64 times as high.
    assert cost(80_000) < 20 * cost(10_000)


def test_the_cost_of_repeated_json_keys_does_not_grow_with_their_depth(tmp_path: Path) -> None:
    def cost(depth: int) -> int:
        many = "[" + '{"b": 1},' * 5000 + '"token=x"]'
        text = '{"a": 1, "a": ' * depth + many + "}" * depth
        times = []
        for _ in range(3):
            begin = time.thread_time_ns()
            record_input(tmp_path, text)
            times.append(time.thread_time_ns() - begin)
        return min(times)

    assert cost(90) < 5 * cost(1)
