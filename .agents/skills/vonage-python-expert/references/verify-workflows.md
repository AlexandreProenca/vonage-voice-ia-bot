# Verify API v2 — Workflow Types & Advanced Usage

## Authentication

Verify v2 works with **API key + secret** OR **JWT (application_id + private_key)**.

---

## Starting a Verification

```python
from vonage_verify import (
    StartVerificationRequest,
    SmsWorkflow,
    WhatsappWorkflow,
    WhatsappInteractiveWorkflow,
    VoiceWorkflow,
    EmailWorkflow,
    SilentAuthWorkflow,
)

request = StartVerificationRequest(
    brand='MyApp',             # brand name shown in message
    workflow=[
        SmsWorkflow(to='5511999999999'),
        VoiceWorkflow(to='5511999999999'),   # fallback if SMS fails
    ],
    code_length=6,             # 4 or 6 digits
    locale='pt-br',            # message locale
    channel_timeout=60,        # seconds before trying next workflow
    client_ref='order-123',    # your internal reference
    fraud_detection=True,
)

response = client.verify.start_verification(request)
request_id = response.request_id
```

---

## Workflow Types

### SMS

```python
SmsWorkflow(
    to='5511999999999',
    app_hash='YOUR_APP_HASH',       # Android app hash for auto-read
    entity_id='ENTITY_ID',          # DLT entity ID (India)
    content_id='CONTENT_ID',        # DLT content ID (India)
)
```

### WhatsApp

```python
WhatsappWorkflow(to='5511999999999', from_='15551234567')
```

### WhatsApp Interactive (button OTP)

```python
WhatsappInteractiveWorkflow(to='5511999999999', from_='15551234567')
```

### Voice (TTS call)

```python
VoiceWorkflow(to='5511999999999')
```

### Email

```python
EmailWorkflow(to='user@example.com', from_='noreply@myapp.com')
```

### Silent Auth (background verification — no user action needed)

```python
SilentAuthWorkflow(
    to='5511999999999',
    redirect_url='https://example.com/callback',    # required for silent auth
    sandbox=False,
)
```

Silent Auth requires a special CAMARA network flow. The user's device makes a request to `redirect_url` over mobile data. See the Network Auth section for the full flow.

---

## Checking the Code

```python
from vonage_verify import CheckCodeRequest

result = client.verify.check_code(
    request_id='REQUEST_ID',
    code='123456'
)

if result.status == 'completed':
    print('Verification successful!')
elif result.status == 'failed':
    print('Wrong code')
```

**Status values:** `completed`, `failed`, `expired`

---

## Cancel a Verification

```python
client.verify.cancel_verification(request_id='REQUEST_ID')
```

---

## Get Verification Status

```python
details = client.verify.get_verification_request('REQUEST_ID')
print(details.status)
print(details.workflow)
```

---

## Verify Legacy (v1)

Use `vonage_verify_legacy` if integrating with existing v1 flows:

```python
from vonage_verify_legacy import VerifyRequest, CheckRequest, Psd2Request

# Start
response = client.verify_legacy.start_verification(
    VerifyRequest(number='5511999999999', brand='MyApp')
)
request_id = response.request_id

# Check
result = client.verify_legacy.check(CheckRequest(request_id=request_id, code='1234'))

# Search
search = client.verify_legacy.search(request_id=request_id)

# Cancel
client.verify_legacy.cancel(request_id=request_id)

# PSD2 (payment verification)
response = client.verify_legacy.start_psd2_verification(
    Psd2Request(number='5511999999999', payee='MyShop', amount=19.99)
)
```

---

## Complete 2FA Flow Example (FastAPI)

```python
from fastapi import FastAPI
from pydantic import BaseModel
from vonage import Vonage, Auth
from vonage_verify import StartVerificationRequest, SmsWorkflow

app = FastAPI()
client = Vonage(Auth(api_key='KEY', api_secret='SECRET'))

# In-memory store (use Redis/DB in production)
pending_verifications = {}

class SendOtpRequest(BaseModel):
    phone: str

class VerifyOtpRequest(BaseModel):
    phone: str
    code: str

@app.post('/send-otp')
async def send_otp(req: SendOtpRequest):
    request = StartVerificationRequest(
        brand='MyApp',
        workflow=[SmsWorkflow(to=req.phone)],
        code_length=6,
    )
    response = client.verify.start_verification(request)
    pending_verifications[req.phone] = response.request_id
    return {'message': 'OTP sent', 'request_id': response.request_id}

@app.post('/verify-otp')
async def verify_otp(req: VerifyOtpRequest):
    request_id = pending_verifications.get(req.phone)
    if not request_id:
        return {'error': 'No pending verification for this number'}
    result = client.verify.check_code(request_id=request_id, code=req.code)
    if result.status == 'completed':
        del pending_verifications[req.phone]
        return {'verified': True}
    return {'verified': False, 'status': result.status}
```
