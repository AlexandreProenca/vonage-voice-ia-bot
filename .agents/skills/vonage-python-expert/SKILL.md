---
name: vonage-python-expert
description: >
  Expert-level guidance for building Python applications with the Vonage Python SDK (v4+).
  Covers SMS, WhatsApp, Voice, Verify (2FA), Messages API, Video, Number Insight, Network APIs,
  authentication (API key/secret and JWT), Pydantic response models, webhook handling, and
  migration from v3 to v4. Always trigger this skill whenever the user mentions vonage,
  vonage-python-sdk, nexmo, sending SMS with Python, WhatsApp API Python, Vonage Voice API,
  Vonage Verify, 2FA with Vonage, vonage_client, vonage.Vonage, vonage_messages, vonage_sms,
  vonage_voice, vonage_verify, or asks to integrate any Vonage communication API in Python —
  even if the request seems simple. Never rely on memory for Vonage SDK details; always use
  this skill.
---

# Vonage Python SDK — Expert Guide (v4+)

## Architecture Overview

The SDK is a **monorepo** with a top-level `vonage` package and specialised sub-packages per API:

| Sub-package                          | API                                                      |
| ------------------------------------ | -------------------------------------------------------- |
| `vonage_sms`                         | SMS API (legacy)                                         |
| `vonage_messages`                    | Messages API (SMS, WhatsApp, RCS, MMS, Viber, Messenger) |
| `vonage_voice`                       | Voice API (NCCO, calls, streams)                         |
| `vonage_verify`                      | Verify v2 (2FA, OTP)                                     |
| `vonage_verify_legacy`               | Verify v1 (legacy)                                       |
| `vonage_video`                       | Video API                                                |
| `vonage_account`                     | Account management                                       |
| `vonage_application`                 | Application management                                   |
| `vonage_number_management`           | Buy/manage numbers                                       |
| `vonage_number_insight`              | Number Insight API                                       |
| `vonage_users`                       | Users API                                                |
| `vonage_subaccounts`                 | Subaccounts API                                          |
| `vonage_jwt`                         | JWT generation/verification                              |
| `vonage_http_client`                 | Raw HTTP client                                          |
| `vonage_identity_insights`           | Identity Insights API                                    |
| `vonage_network_auth`                | Network Auth (CAMARA)                                    |
| `vonage_network_sim_swap`            | SIM Swap API                                             |
| `vonage_network_number_verification` | Number Verification API                                  |

**Install:** `pip install vonage`

---

## 1. Client Instantiation

```python
from vonage import Vonage, Auth, HttpClientOptions

# API key + secret (most REST APIs)
auth = Auth(api_key='YOUR_API_KEY', api_secret='YOUR_API_SECRET')

# Application ID + private key (JWT-authenticated APIs: Voice, Messages, Video)
auth = Auth(application_id='YOUR_APP_ID', private_key='path/to/private.key')
# or pass key as string:
auth = Auth(application_id='YOUR_APP_ID', private_key='-----BEGIN PRIVATE KEY-----\n...')

options = HttpClientOptions(api_host='api.nexmo.com', timeout=30)

client = Vonage(auth=auth, http_client_options=options)
```

**Important:** JWT auth is required for Voice, Messages, and Video APIs. API key/secret for SMS legacy, Account, Numbers, Verify.

---

## 2. Response Handling

All responses are **Pydantic models**. Use `model_dump()` / `model_dump_json()`:

```python
response = client.sms.send(message)
print(response.model_dump(exclude_unset=True))
print(response.model_dump_json())
```

---

## 3. SMS API (Legacy)

```python
from vonage_sms import SmsMessage, SmsResponse

message = SmsMessage(
    to='5511999999999',
    from_='MyBrand',
    text='Hello from Vonage!'
)
response: SmsResponse = client.sms.send(message)

# Check status
for msg in response.messages:
    if msg.status == '0':
        print(f'Sent! ID: {msg.message_id}')
    else:
        print(f'Error: {msg.error_text}')
```

---

## 4. Messages API (Multi-channel)

**Requires JWT auth** (application_id + private_key).

```python
from vonage_messages import Sms, WhatsappText, WhatsappImage, MessengerResource

# SMS via Messages API
msg = Sms(from_='Vonage', to='5511999999999', text='Hello!')
client.messages.send(msg)

# WhatsApp text
msg = WhatsappText(
    from_='15551234567',
    to='5511999999999',
    text='Hello via WhatsApp!'
)
client.messages.send(msg)

# WhatsApp image
from vonage_messages import WhatsappImage, WhatsappImageResource
msg = WhatsappImage(
    from_='15551234567',
    to='5511999999999',
    image=WhatsappImageResource(url='https://example.com/img.jpg', caption='Look at this!')
)
client.messages.send(msg)
```

**All message types:** `Sms`, `MmsImage`, `MmsVcard`, `MmsAudio`, `MmsVideo`,
`RcsText`, `RcsImage`, `RcsVideo`, `RcsFile`, `RcsCustom`,
`WhatsappText`, `WhatsappImage`, `WhatsappAudio`, `WhatsappVideo`, `WhatsappFile`,
`WhatsappTemplate`, `WhatsappSticker`, `WhatsappCustom`,
`MessengerText`, `MessengerImage`, `MessengerAudio`, `MessengerVideo`, `MessengerFile`,
`ViberText`, `ViberImage`, `ViberVideo`, `ViberFile`

---

## 5. Verify API v2 (2FA / OTP)

```python
from vonage_verify import StartVerificationRequest, SmsWorkflow, WhatsappWorkflow

# Start verification (send OTP via SMS)
request = StartVerificationRequest(
    brand='MyApp',
    workflow=[SmsWorkflow(to='5511999999999')]
)
response = client.verify.start_verification(request)
request_id = response.request_id

# Check code submitted by user
result = client.verify.check_code(request_id=request_id, code='1234')
if result.status == 'completed':
    print('Verified!')

# Cancel verification
client.verify.cancel_verification(request_id)
```

**Workflow types:** `SmsWorkflow`, `WhatsappWorkflow`, `WhatsappInteractiveWorkflow`,
`VoiceWorkflow`, `EmailWorkflow`, `SilentAuthWorkflow`

---

## 6. Voice API (NCCO)

**Requires JWT auth.**

```python
from vonage_voice import CreateCallRequest, Talk, PhoneEndpoint

# Outbound call with text-to-speech
ncco = [Talk(text='Hello! This is a test call from Vonage.', language='en-US')]
call = CreateCallRequest(
    to=[PhoneEndpoint(number='5511999999999')],
    from_=PhoneEndpoint(number='15551234567'),
    ncco=ncco
)
response = client.voice.create_call(call)
print(response.uuid)

# NCCO building blocks:
# Talk(text, language, style, loop)
# Connect(endpoint, from_, event_url)
# Record(format, split, channels, event_url, end_on_silence)
# Stream(stream_url, loop, level)
# Input(type, dtmf, speech, event_url)
# Notify(payload, event_url, event_method)
```

---

## 7. Number Management

```python
from vonage_number_management import SearchNumbersFilter, BuyNumberRequest

# Search available numbers
filter = SearchNumbersFilter(country='BR', features=['VOICE', 'SMS'], size=10)
numbers, count, next_page = client.number_management.search_numbers(filter)

# Buy a number
buy_request = BuyNumberRequest(country='BR', msisdn='5511999999999')
client.number_management.buy_number(buy_request)

# List owned numbers
my_numbers, count, next_page = client.number_management.list_numbers()
```

---

## 8. Number Insight API

```python
from vonage_number_insight import BasicInsightRequest, StandardInsightRequest

# Basic insight
result = client.number_insight.basic_insight(BasicInsightRequest(number='5511999999999'))
print(result.country_code, result.international_format_number)

# Standard insight (includes carrier info)
result = client.number_insight.standard_insight(
    StandardInsightRequest(number='5511999999999', cnam=True)
)
print(result.current_carrier.name)
```

---

## 9. Application Management

```python
from vonage_application import ApplicationConfig, Capabilities, Voice, VoiceWebhooks, VoiceUrl

# Create application
voice = Voice(
    webhooks=VoiceWebhooks(
        answer_url=VoiceUrl(address='https://example.com/ncco'),
        event_url=VoiceUrl(address='https://example.com/event'),
    )
)
config = ApplicationConfig(name='My App', capabilities=Capabilities(voice=voice))
app = client.application.create_application(config)
print(app.id)

# List, get, update, delete
apps, next_page = client.application.list_applications()
app = client.application.get_application('APP_ID')
client.application.delete_application('APP_ID')
```

---

## 10. JWT Standalone Usage

```python
from vonage_jwt import JwtClient, verify_signature

# Generate a JWT
jwt_client = JwtClient(application_id='APP_ID', private_key='path/to/key.pem')
token = jwt_client.generate_application_jwt()

# With custom claims
import time
claims = {'jti': 'unique-id', 'nbf': int(time.time()) + 100}
token = jwt_client.generate_application_jwt(claims)

# Verify a JWT
is_valid = verify_signature(token, 'SIGNATURE_SECRET')
```

---

## 11. Error Handling

```python
from vonage_http_client import HttpRequestError

try:
    response = client.sms.send(message)
except HttpRequestError as e:
    print(f'HTTP error: {e.response.status_code} — {e.message}')
```

Always wrap API calls in try/except for production code. Common errors:

- `401` — Invalid credentials / expired JWT
- `402` — Insufficient funds
- `429` — Rate limited
- `422` — Validation error (check your Pydantic model fields)

---

## 12. Webhook Handling (Flask/FastAPI example)

```python
# FastAPI inbound SMS / delivery receipt
from fastapi import FastAPI, Request

app = FastAPI()

@app.post('/webhooks/inbound-sms')
async def inbound_sms(request: Request):
    data = await request.json()
    # data: {'msisdn': '...', 'to': '...', 'messageId': '...', 'text': '...', ...}
    return {'status': 'ok'}

@app.post('/webhooks/delivery-receipt')
async def delivery_receipt(request: Request):
    data = await request.json()
    # data: {'messageId': '...', 'status': 'delivered', 'msisdn': '...', ...}
    return {'status': 'ok'}

# Voice answer webhook: return NCCO as JSON
@app.get('/webhooks/answer')
async def answer():
    ncco = [{'action': 'talk', 'text': 'Hello!', 'language': 'en-US'}]
    return ncco
```

---

## 13. Common Pitfalls & Best Practices

- **v3 vs v4:** The SDK was completely rewritten in v4. Old patterns like `client.sms.send_message({...})` no longer work. Always use Pydantic model objects.
- **Auth type matters:** Messages/Voice/Video require `application_id + private_key`. Account/SMS/Numbers use `api_key + api_secret`.
- **Region hosts:** Some APIs (WhatsApp mark-as-read, RCS revoke) need `api_host='api-eu.vonage.com'` in `HttpClientOptions`.
- **Pydantic models:** Pass keyword arguments, not dicts, unless the method explicitly accepts a dict.
- **Phone number format:** Use E.164 format — country code + number, no `+` or spaces (e.g., `'5511999999999'` for Brazil).
- **`exclude_unset=True`:** Use `model_dump(exclude_unset=True)` to avoid sending null fields to the API.

---

## 14. Reference Files

For deep dives into specific APIs, see:

- `references/voice-ncco.md` — Full NCCO action reference
- `references/messages-channels.md` — All message channel models with fields
- `references/verify-workflows.md` — Verify v2 workflow types and silent auth flow

> Load these only when a user asks for advanced details about that specific API area.
