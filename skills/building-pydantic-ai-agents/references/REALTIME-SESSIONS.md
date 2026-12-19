### Realtime (speech-to-speech) sessions

For voice models that stream audio over a persistent connection (OpenAI Realtime, Azure OpenAI,
Gemini Live, or xAI Grok Voice), use
`agent.realtime().session()` instead of `run()`. It reuses the agent's tools and instructions and runs
the tool loop for you. Stream input with `send_audio`/`send`, and iterate the
session to consume the **same part/event vocabulary as a streamed run** — `PartStartEvent` /
`PartDeltaEvent` / `PartEndEvent` carrying `SpeechPart`s and `ToolCallPart`s, plus
`FunctionToolCallEvent` / `FunctionToolResultEvent`, plus realtime control events (`RealtimeInputSpeechStartEvent`,
`RealtimeInputSpeechEndEvent`, `RealtimeResponseInterruptedEvent`, ...). A part's `index` identifies it for the whole
session: when text of an output item's transcript arrives after a later item started, the session streams that part
again under the same `index`, so keep parts by `index`. Use `RealtimeTurnCompleteEvent` as the exchange
boundary, when generation and tool work are complete. This is not always the end of audible speech:
on WebRTC sidebands, track playback with `RealtimeOutputSpeechStartEvent` and `RealtimeOutputSpeechEndEvent`. Before
passing raw microphone bytes to `send_audio`, convert them to mono PCM16 at `session.audio_input_sample_rate`; raw
chunks carry no sample-rate metadata.
After `RealtimeTurnCompleteEvent` (or a greeting's finalized `SpeechPart`), await
`session.wait_for_playback()` before closing the session or opening the microphone. It waits for the single
device-paced `stream_audio()` view to account for all audio emitted so far — played, discarded on a barge-in or a
full buffer, or emitted before the view subscribed; it requires exactly one audio view.

```python {test="skip"}
import anyio

from pydantic_ai import Agent
from pydantic_ai.messages import (
    PartDeltaEvent,
    PartEndEvent,
    SpeechPart,
    SpeechPartDelta,
)
from pydantic_ai.realtime import RealtimeSessionErrorEvent, RealtimeTurnCompleteEvent
from pydantic_ai.realtime.openai import OpenAIRealtimeModelSettings

agent = Agent(instructions='You are a helpful voice assistant.')


async def main(microphone_chunk: bytes):
    settings = OpenAIRealtimeModelSettings(openai_voice='alloy', turn_detection=False)
    async with agent.realtime(
        'openai:gpt-realtime', model_settings=settings
    ).session() as session:
        # The chunk must already be mono PCM16 at `session.audio_input_sample_rate`.
        await session.send_audio(microphone_chunk)
        await session.commit_audio()
        await session.create_response()
        # Input transcription can finish after the model exchange. Give it a
        # bounded grace period so a missing transcript cannot hang the session.
        turn_complete = user_turn_complete = False
        with anyio.move_on_after(None) as transcript_wait:
            async for event in session:
                match event:
                    case PartDeltaEvent(delta=SpeechPartDelta(audio_chunk=chunk)) if chunk:
                        ...  # play audio out
                    case PartEndEvent(part=SpeechPart(speaker='user', transcript=t)):
                        if t is not None:
                            print('user said:', t)
                        user_turn_complete = True
                    case RealtimeTurnCompleteEvent():
                        turn_complete = True
                        transcript_wait.deadline = anyio.current_time() + 1
                    case RealtimeSessionErrorEvent(message=message, recoverable=True):
                        # The connection remains usable, but this turn may not complete.
                        raise RuntimeError(message)
                if turn_complete and user_turn_complete:
                    break

    # A session builds ordinary ModelMessage history: hand it off to a text agent.
    notes = Agent('openai:gpt-5.2', instructions='Summarize.')
    await notes.run(message_history=session.all_messages())
```

Key facts for building realtime agents:

- **A string sent with `session.send()` solicits a response**: use `respond=False` to add passive
  text context. Images are context-only by default; use `respond=True` to ask for a response to an
  image. Never pair `session.send('...')` with `session.create_response()`, because that asks twice.
  A string sent during a reply queues on OpenAI/Azure/xAI and Gemini 2.5, but interrupts the active
  reply on Gemini 3.1. On OpenAI GPT-Live a string is never a user turn at all: it is context the model
  relays or answers (even with `respond=False`, which only doesn't *request* speech), it only lands
  while audio is flowing (set `openai_live_idle_audio=True` for a session with no microphone), and text over 500 tokens raises `UserError`. Gemini speech models reject text output before connect, except the Vertex
  `gemini-live-2.5-flash` half-cascade, which answers in text.
- **History handoff is the marquee integration**: `session.all_messages()` / `session.new_messages()`
  return real `ModelMessage`s; seed with `realtime(model, message_history=...).session()`, or with
  `conversation=result.conversation` to carry the running usage and `conversation_id` too. Transcripts
  stay attached to the user turn they describe even when they arrive after its response, and a turn
  started while the model is still answering (barge-in) is recorded after that answer. A reported
  speech segment whose transcript never arrives remains represented by retained audio or a content-less
  `SpeechPart` when the session closes. Transcripts are what carry over; a model whose profile sets
  `supports_seeding_audio` can also replay retained transcript-less *user* audio recorded at its input
  rate, and assistant audio is never replayed. Streamed images all reach the provider, but
  history keeps a sampled (`retain_images_every_n`) and bounded (`retain_images_max`, default `100`,
  oldest evicted first) record. Audio kept by `audio_retention` is bounded too (`retain_audio_max_seconds`,
  default `1800`, oldest evicted first, transcripts kept).
- **Usage and cost**: each recorded `ModelResponse` carries its response usage, while `session.usage`
  is cumulative; priced models get a `genai-prices` cost and enforce `UsageLimits.cost_limit`.
- **Context window**: `session.context_window_used` (and `ctx.context_window_used` in a session's tools)
  is the fraction in use: reported by OpenAI GPT-Live, computed from the latest response's tokens on
  OpenAI/Azure/Gemini, and `None` on xAI. It can drop after server-side compaction or truncation, which
  no provider announces; tune it with `openai_truncation` (OpenAI Realtime and Azure, not GPT-Live) or
  `google_context_compression` (Gemini).
- **No `output_type`**: realtime models don't do structured output. Delegate hard work to a text
  agent behind a tool, or hand off history afterwards.
- **Check the model profile before calling profile-gated methods**: `model.profile` (a
  `RealtimeModelProfile`, the realtime counterpart to `ModelProfile`) reports
  `supports_manual_turn_control`, `supports_interruption`, `supports_image_input`,
  `supports_output_truncation`, and `supports_session_seeding`. OpenAI Realtime and Azure OpenAI
  support all of these; OpenAI GPT-Live supports only `supports_session_seeding` (from text) and
  `supports_image_input` with `image_input_requires_response` (an image goes to its backend, sent with
  `respond=True`), since it owns turn-taking; Gemini Live lacks `supports_manual_turn_control`,
  `supports_interruption`, and `supports_output_truncation` (automatic VAD only). Calling an unsupported method raises `UserError` up front.
- **Turn detection**: use the shared `TurnDetection` setting for sensitivity, prefix padding, and
  silence duration across providers. Use `openai_turn_detection`, `xai_turn_detection`, or
  `google_vad` only for finer provider-specific control; when present, they fully override the shared
  setting. Automatic detection is on by default (`True`); set `turn_detection=False` for push-to-talk
  (OpenAI/Azure/xAI only — Gemini has no manual turn controls and raises).
- **Barge-in** (the user speaking over the model): pass `handle_barge_in=True` to `.session()` and
  the session owns the local half — flushing the audio the user will never hear, truncating the
  provider's transcript to what was played, and adding a client cancel only on providers whose own
  turn detection isn't already cancelling. Off by default, and it needs playback to drain a single
  device-paced `stream_audio()` iterator (the position it tracks); with none or several it stands
  down. To keep the trigger yourself, `session.interrupt(played_bytes=session.played_audio_bytes)`
  gets the same treatment on your own signal. A playback layer that buffers ahead of the device
  makes `played_audio_bytes` read too far: count real device consumption and pass `played_ms`.
- **Mute with server VAD**: keep sending zero-valued PCM16 frames at the normal cadence. Sending
  nothing can leave an open speech segment open; pure tones do not reliably trigger speech VAD.
  Under manual turn control, stop sending and call `clear_audio()` instead.
- **Tools**: every tool runs in the background, so a slow tool never blocks the session. Whether
  the model keeps speaking and answering meanwhile is the profile's `async_tool_call_mode`:
  `'always'` (OpenAI, Azure, GPT-Live, xAI, `gemini-3.8-live-extended-thinking`), `'optional'`
  (Gemini native-audio and `gemini-3.8-live`, on only with the shared `async_tool_calls=True`
  setting, which the other models ignore), or `'never'` (other Gemini Live models). Don't use the
  deprecated `google_async_tool_calls` setting or `supports_async_tool_calls` profile flag.
  `gemini-3.8-live-extended-thinking` has no blocking mode and reasons in the background —
  it speaks a filler, runs the tool, and speaks again inside one exchange, so read
  `RealtimeTurnCompleteEvent` or await `session.wait_for_reply()` rather than watching each response
  to know it's done. An unhandled tool
  exception is raised from session iteration while it is active; otherwise it ends `stream_audio()` and
  `stream_transcripts()` and is raised when the session context closes. The next outbound method
  raises an already-ended receive side's failure instead, and every failure is delivered only once.
  Its call is recorded with `outcome='failed'`, leaving history valid for a standard-agent handoff.
  An `on_tool_execute_error` capability can return a replacement result or raise `ModelRetry` to keep
  the session running. To end the call from a tool, await `ctx.realtime_session.hang_up()` for a clean
  hang-up (the tool does not resume, its call is recorded as interrupted, and a concurrent
  `send_audio()` async iterable returns cleanly at its next chunk), or call `ctx.cancel()` to make
  the session context raise `RunCancelled`. A watchdog can also await `session.close()` safely:
  cancelling the watchdog does not interrupt teardown, and the session context waits for teardown
  before exiting. While iteration is running the loop ends cleanly and `session.result` is settled.
- **Approval**: approval-gated and deferred tools are resolved inline by a `HandleDeferredToolCalls`
  handler (and refused without one); as in a run, `DeferredToolRequestsEvent` is emitted before the
  handler runs, and `DeferredToolResultsEvent` once it has resolved the call.
- **Late event consumption is bounded**: while nothing is iterating the session, it retains only the
  most recent 512 `PartDeltaEvent`s and the most recent 512 structural events, so a long call that
  nobody iterates cannot grow without bound. Parts are dropped whole, so a late iterator never sees a
  delta without its `PartStartEvent`. A parked failure is always retained. An active
  `async for event in session` remains lossless.
- **Browser WebRTC (OpenAI and Azure OpenAI)**: for browser voice agents, relay the browser's SDP
  offer server-side with `agent.realtime(model).answer_webrtc_offer(sdp_offer)` — the agent's
  resolved instructions and tools are baked in and the API key stays on the server — then attach a
  control-plane **sideband** with `.session(provider_session=answer.session)`. The browser owns the
  audio; the sideband session runs tools and builds history (its audio methods raise, and
  `audio_retention` must stay `'transcript_only'`). Closing the sideband only detaches it: call
  `session.hang_up()` (or `agent.realtime(model).hang_up(answer.session)`) to end the browser's call (OpenAI only).
- **Browser WebSocket relays**: `handle_barge_in=True` cannot know browser playback position because
  forwarded chunks count as played. Have the browser report real playback and pass it to
  `interrupt(played_bytes=...)`; `played_ms=` does not flush session-queued audio.

See the [Realtime guide](https://pydantic.dev/docs/ai/realtime/overview/) for the full walkthrough.
