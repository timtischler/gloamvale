"""LLM agent and provider clients, without any network calls."""

import asyncio

import pytest

from gloamvale.llm.clients import (
    AnthropicClient,
    LLMClient,
    LLMError,
    LLMFatalError,
    LLMRefusal,
    LLMResponse,
    OpenAICompatibleClient,
    make_client,
    split_think_tags,
)
from gloamvale.llm.config import ConfigError, build_llm_config
from gloamvale.moderator import GameSettings, Moderator
from gloamvale.players.bots import RandomBot
from gloamvale.players.llm_agent import LLMAgent, parse_json_object
from gloamvale.protocol import ChoiceRequest, FatalPlayerError, Option
from gloamvale.roles import Role


def mock_agent(name, model="mock"):
    return LLMAgent(name, "Test personality.", make_client(build_llm_config({"provider": "mock", "model": model})))


# ---------------------------------------------------------------- parsing


@pytest.mark.parametrize(
    "text",
    [
        '{"choice": "skip"}',
        '```json\n{"choice": "skip"}\n```',
        'Sure! Here it is: {"choice": "skip"} Hope that helps.',
        'Thinking {not json} ... final: {"thoughts": "a {brace} inside", "choice": "skip"}',
    ],
)
def test_parse_json_object_tolerates_wrapping(text):
    assert parse_json_object(text)["choice"] == "skip"


def test_parse_json_object_rejects_garbage():
    with pytest.raises(ValueError):
        parse_json_object("no json here")


def test_split_think_tags():
    assert split_think_tags("<think>hmm</think>{\"a\": 1}") == ('{"a": 1}', "hmm")
    assert split_think_tags("reasoning only</think>{}") == ("{}", "reasoning only")


# ---------------------------------------------------------------- agents in games


def test_mock_agents_play_a_full_game_with_retries_and_no_fallbacks():
    players = [mock_agent("Ada"), mock_agent("Bram", "mock-flaky"), mock_agent("Cleo"), RandomBot("Dov")]
    settings = GameSettings(seed=11, discussion_rounds=2)
    result = asyncio.run(Moderator(players, settings).run())
    assert result.fallbacks == 0
    bram = players[1]
    assert any(not c.ok for c in bram.calls) and all(c.ok for c in bram.calls if c.attempt == 2)


def test_broken_model_falls_back_without_crashing():
    players = [mock_agent("Ada", "mock-broken"), mock_agent("Bram"), mock_agent("Cleo")]
    result = asyncio.run(Moderator(players, GameSettings(seed=2, discussion_rounds=1)).run())
    assert result.fallbacks >= 2  # at least Ada's speech and vote
    assert "Ada" in result.votes


def test_agent_only_knows_its_own_private_information():
    players = [mock_agent(n) for n in ("Ada", "Bram", "Cleo")]
    deal = [Role(r) for r in ["seer", "werewolf", "villager", "robber", "werewolf", "drunk"]]
    asyncio.run(Moderator(players, GameSettings(fixed_deal=deal, discussion_rounds=1, seed=1)).run())
    ada, bram, cleo = players
    assert ada.memory.private[0] == "You were dealt the Seer."
    assert bram.memory.private[0] == "You were dealt the Werewolf."
    prompt = cleo.speech_prompt  # build a prompt from Cleo's memory
    assert "Seer" not in "\n".join(cleo.memory.private)
    assert all("[secret]" not in line for line in cleo.memory.public)
    assert callable(prompt)


def test_choice_prompt_lists_every_option_and_agent_validates():
    agent = mock_agent("Ada")
    request = ChoiceRequest(
        kind="vote",
        prompt="Vote.",
        options=(Option("Bram", "Vote for Bram"), Option("Mary Ann", "Vote for Mary Ann")),
    )
    text = agent.choice_prompt(request)
    assert '- "Mary Ann": Vote for Mary Ann' in text
    reply = asyncio.run(agent.choose(request))
    assert reply.value in ("Bram", "Mary Ann")


class Refuser(LLMClient):
    async def _complete(self, system, user):
        raise LLMRefusal("refused")


class AuthFailure(LLMClient):
    async def _complete(self, system, user):
        err = RuntimeError("invalid x-api-key")
        err.status_code = 401
        raise err


def test_setup_errors_stop_the_game_with_the_player_named():
    agent = LLMAgent("Ada", "x", AuthFailure(build_llm_config({"provider": "mock", "model": "mock"})))
    players = [agent, mock_agent("Bram"), mock_agent("Cleo")]
    with pytest.raises(FatalPlayerError, match=r"^Ada: .*HTTP 401"):
        asyncio.run(Moderator(players, GameSettings(seed=4, discussion_rounds=1)).run())
    assert len(agent.calls) == 1  # no retry


def test_anthropic_sdk_errors_map_to_fatal(keys):
    import anthropic

    client = AnthropicClient(build_llm_config({"provider": "anthropic", "model": "claude-nope"}))

    import httpx2

    async def create(**kwargs):
        request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
        response = httpx2.Response(404, request=request)
        raise anthropic.NotFoundError("model: claude-nope", response=response, body=None)

    client.client.messages.create = create
    with pytest.raises(LLMFatalError, match="HTTP 404"):
        asyncio.run(client.complete("S", "U"))


def test_refusal_is_not_retried_and_falls_back():
    agent = LLMAgent("Ada", "x", Refuser(build_llm_config({"provider": "mock", "model": "mock"})))
    players = [agent, mock_agent("Bram"), mock_agent("Cleo")]
    result = asyncio.run(Moderator(players, GameSettings(seed=4, discussion_rounds=1)).run())
    assert result.fallbacks >= 2
    assert all(c.attempt == 1 for c in agent.calls)


# ---------------------------------------------------------------- provider requests


@pytest.fixture
def keys(monkeypatch):
    for var in ("OPENAI_API_KEY", "XAI_API_KEY", "NOUS_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(var, "test-key")


def test_openai_request_uses_reasoning_effort(keys):
    client = OpenAICompatibleClient(build_llm_config({"provider": "openai", "model": "gpt-5.5", "effort": "low"}))
    req = client._request("SYS", "USER")
    assert req["reasoning_effort"] == "low"
    assert req["max_completion_tokens"] == 16000
    assert req["messages"][0] == {"role": "system", "content": "SYS"}
    assert "temperature" not in req


def test_xai_request_targets_xai_and_uses_reasoning_effort(keys):
    client = OpenAICompatibleClient(build_llm_config({"provider": "grok", "model": "grok-4.7", "effort": "high"}))
    assert str(client.client.base_url).startswith("https://api.x.ai/v1")
    assert client._request("S", "U")["reasoning_effort"] == "high"


def test_default_effort_sends_nothing(keys):
    client = OpenAICompatibleClient(build_llm_config({"provider": "openai", "model": "gpt-5.5", "effort": "default"}))
    assert "reasoning_effort" not in client._request("S", "U")


def test_nous_effort_toggles_hermes_thinking(keys):
    on = OpenAICompatibleClient(build_llm_config({"provider": "nous", "model": "Hermes-4-405B", "effort": "high"}))
    off = OpenAICompatibleClient(build_llm_config({"provider": "nous", "model": "Hermes-4-405B", "effort": "none"}))
    req_on, req_off = on._request("SYS", "U"), off._request("SYS", "U")
    assert "<think>" in req_on["messages"][0]["content"] and req_on["messages"][0]["content"].endswith("SYS")
    assert req_off["messages"][0]["content"] == "SYS"
    assert "reasoning_effort" not in req_on and req_on["max_tokens"] == 12000
    assert str(on.client.base_url).startswith("https://inference-api.nousresearch.com/v1")


def test_missing_key_is_a_config_error(monkeypatch):
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    with pytest.raises(ConfigError):
        OpenAICompatibleClient(build_llm_config({"provider": "xai", "model": "grok-4.7"}))


class FakeAnthropicResponse:
    def __init__(self, stop_reason="end_turn", text='{"choice": "skip"}'):
        self.stop_reason = stop_reason
        self.stop_details = None
        self.model = "claude-opus-5-5"
        self.content = [type("B", (), {"type": "text", "text": text})()] if text else []
        self.usage = type("U", (), {"input_tokens": 10, "output_tokens": 5})()


def _capture_anthropic(client, stop_reason="end_turn"):
    seen = {}

    async def create(**kwargs):
        seen.update(kwargs)
        return FakeAnthropicResponse(stop_reason)

    client.client.messages.create = create
    client.client.beta.messages.create = create
    return seen


def test_anthropic_effort_and_refusal_fallback(keys):
    client = AnthropicClient(build_llm_config({"provider": "anthropic", "model": "claude-opus-5-5", "effort": "medium"}))
    seen = _capture_anthropic(client)
    resp = asyncio.run(client.complete("SYS", "USER"))
    assert isinstance(resp, LLMResponse) and resp.text == '{"choice": "skip"}'
    assert seen["output_config"] == {"effort": "medium"}
    assert seen["fallbacks"] == "default" and seen["betas"] == ["server-side-fallback-2026-07-01"]
    assert seen["system"] == "SYS" and "temperature" not in seen
    assert seen["thinking"] == {"type": "adaptive", "display": "summarized"}


def test_prompts_ask_for_a_note_not_reasoning():
    agent = mock_agent("Ada")
    request = ChoiceRequest(kind="vote", prompt="Vote.", options=(Option("Bram", "Vote for Bram"),))
    text = agent.system_prompt() + agent.choice_prompt(request)
    assert '"note"' in text
    assert "reasoning" not in text.lower() and "thoughts" not in text.lower()


def test_anthropic_older_model_skips_fallbacks_and_refusal_raises(keys):
    client = AnthropicClient(build_llm_config({"provider": "anthropic", "model": "claude-haiku-5-5"}))
    seen = _capture_anthropic(client, stop_reason="refusal")
    with pytest.raises(LLMRefusal):
        asyncio.run(client.complete("S", "U"))
    assert "fallbacks" not in seen and "output_config" not in seen


def test_anthropic_says_when_thinking_used_up_the_output_limit(keys):
    client = AnthropicClient(build_llm_config({"provider": "anthropic", "model": "claude-haiku-5-5", "effort": "xhigh"}))

    async def create(**kwargs):
        return FakeAnthropicResponse(stop_reason="max_tokens", text="")

    client.client.messages.create = create
    with pytest.raises(LLMError, match="output tokens thinking"):
        asyncio.run(client.complete("S", "U"))


def test_anthropic_rejects_unknown_effort(keys):
    with pytest.raises(ConfigError):
        AnthropicClient(build_llm_config({"provider": "anthropic", "model": "claude-opus-5-5", "effort": "minimal"}))
