# Voice API — NCCO Action Reference

NCCO (Nexmo Call Control Object) is a JSON array of actions that controls a Vonage Voice call.

## Table of Contents

1. [Talk](#talk)
2. [Stream](#stream)
3. [Input (DTMF + Speech)](#input)
4. [Record](#record)
5. [Connect](#connect)
6. [Notify](#notify)
7. [Conversation](#conversation)

---

## Talk

Text-to-speech playback.

```python
from vonage_voice import Talk

Talk(
    text='Hello, this is a test.',
    language='pt-BR',      # optional, default 'en-US'
    style=0,               # voice style index, optional
    premium=False,         # premium TTS, optional
    loop=1,                # number of times to repeat, 0 = infinite
    level=0,               # audio level -1 to 1
    bargeIn=False,         # allow caller to interrupt
)
```

Supported languages include: `en-US`, `pt-BR`, `pt-PT`, `es-ES`, `fr-FR`, `de-DE`, `it-IT`, etc.

---

## Stream

Play an audio file URL.

```python
from vonage_voice import Stream

Stream(
    streamUrl=['https://example.com/audio.mp3'],
    level=0,       # -1 to 1
    bargeIn=False,
    loop=1,
)
```

---

## Input (DTMF + Speech)

Collect DTMF digits or speech from the caller.

```python
from vonage_voice import Input, Dtmf, Speech

Input(
    type=['dtmf'],               # 'dtmf', 'speech', or both
    dtmf=Dtmf(
        timeOut=3,               # wait seconds after last digit
        maxDigits=4,
        submitOnHash=True,
    ),
    eventUrl=['https://example.com/dtmf'],
    eventMethod='POST',
)

# Speech input
Input(
    type=['speech'],
    speech=Speech(
        language='pt-BR',
        endOnSilence=1,
        uuid=['CALL_UUID'],
    ),
    eventUrl=['https://example.com/speech'],
)
```

---

## Record

Record a call or part of it.

```python
from vonage_voice import Record

Record(
    format='mp3',                  # 'mp3' or 'wav'
    split='conversation',          # split stereo recording
    channels=2,
    endOnSilence=3,                # end recording after N seconds of silence
    endOnKey='#',
    timeOut=60,
    beepStart=True,
    eventUrl=['https://example.com/recording'],
    eventMethod='POST',
)
```

---

## Connect

Connect the call to an endpoint (phone, WebSocket, SIP, App).

```python
from vonage_voice import Connect, PhoneEndpoint, WebSocketEndpoint, SipEndpoint, AppEndpoint

# Connect to a phone number
Connect(
    endpoint=[PhoneEndpoint(number='5511999999999', dtmfAnswer='1p2p3p')],
    from_='15551234567',
    timeout=30,
    limit=7200,
    machineDetection='hangup',  # or 'continue'
    eventUrl=['https://example.com/event'],
    ringbackTone='https://example.com/ringback.mp3',
)

# Connect to a WebSocket
Connect(
    endpoint=[WebSocketEndpoint(
        uri='wss://example.com/ws',
        contentType='audio/l16;rate=16000',
        headers={'userId': '123'},
    )],
    eventUrl=['https://example.com/event'],
)

# Connect to SIP
Connect(
    endpoint=[SipEndpoint(uri='sip:user@sip.example.com')],
)

# Connect to an in-app user
Connect(
    endpoint=[AppEndpoint(user='alice')],
)
```

---

## Notify

Send a custom payload to your webhook mid-call.

```python
from vonage_voice import Notify

Notify(
    payload={'event': 'menu_selected', 'choice': '1'},
    eventUrl=['https://example.com/notify'],
    eventMethod='POST',
)
```

---

## Conversation

Put the caller into a named conversation (conference call).

```python
from vonage_voice import Conversation

Conversation(
    name='my-conference-room',
    startOnEnter=True,
    endOnExit=False,
    mute=False,
    canSpeak=['UUID1', 'UUID2'],
    canHear=['UUID1'],
    record=True,
    eventUrl=['https://example.com/event'],
)
```

---

## Outbound Call Management

```python
# Get a call
call = client.voice.get_call(uuid='CALL_UUID')

# List calls
from vonage_voice import ListCallsFilter
calls, count, next_page = client.voice.list_calls(
    ListCallsFilter(status='answered', page_size=10)
)

# Hang up
client.voice.hangup('CALL_UUID')

# Transfer call to new NCCO
from vonage_voice import TransferDestination, TransferCallRequest
dest = TransferDestination(url=['https://example.com/new-ncco'])
client.voice.transfer_call_ncco('CALL_UUID', TransferCallRequest(destination=dest))

# Mute/unmute
client.voice.mute('CALL_UUID')
client.voice.unmute('CALL_UUID')

# Play TTS into live call
from vonage_voice import AudioStreamRequest
client.voice.play_tts('CALL_UUID', AudioStreamRequest(text='New message!'))

# Stop TTS
client.voice.stop_tts('CALL_UUID')

# Play audio into live call
client.voice.play_audio('CALL_UUID', AudioStreamRequest(stream_url=['https://example.com/audio.mp3']))
client.voice.stop_audio('CALL_UUID')
```
