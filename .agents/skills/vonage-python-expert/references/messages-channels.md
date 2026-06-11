# Messages API — All Channels & Models

All models are imported from `vonage_messages`. Requires JWT auth (application_id + private_key).

## Table of Contents

1. [SMS](#sms)
2. [MMS](#mms)
3. [WhatsApp](#whatsapp)
4. [RCS](#rcs)
5. [Messenger (Facebook)](#messenger)
6. [Viber](#viber)

---

## SMS

```python
from vonage_messages import Sms

Sms(
    from_='Vonage',
    to='5511999999999',
    text='Hello!',
    channel='sms',          # set automatically
    ttl=900000,             # time-to-live in ms (optional)
    client_ref='my-ref',    # your internal reference (optional)
    webhook_url='https://example.com/status',  # override status webhook
    webhook_version='v1',
)
```

---

## MMS

```python
from vonage_messages import MmsImage, MmsVcard, MmsAudio, MmsVideo
from vonage_messages import MmsImageResource

MmsImage(
    from_='15551234567',
    to='15559876543',
    image=MmsImageResource(
        url='https://example.com/image.jpg',
        caption='Check this out!'
    )
)
# Also: MmsVcard(vcard=...), MmsAudio(audio=...), MmsVideo(video=...)
```

---

## WhatsApp

### Text

```python
from vonage_messages import WhatsappText

WhatsappText(
    from_='15551234567',
    to='5511999999999',
    text='Hello from WhatsApp!',
    context={'message_uuid': 'UUID-TO-REPLY-TO'},  # reply to a message
)
```

### Image

```python
from vonage_messages import WhatsappImage, WhatsappImageResource

WhatsappImage(
    from_='15551234567',
    to='5511999999999',
    image=WhatsappImageResource(url='https://example.com/img.jpg', caption='Nice!')
)
```

### Audio / Video / File

```python
from vonage_messages import WhatsappAudio, WhatsappVideo, WhatsappFile
from vonage_messages import WhatsappAudioResource, WhatsappVideoResource, WhatsappFileResource

WhatsappAudio(from_='...', to='...', audio=WhatsappAudioResource(url='https://...'))
WhatsappVideo(from_='...', to='...', video=WhatsappVideoResource(url='https://...', caption='...'))
WhatsappFile(from_='...', to='...', file=WhatsappFileResource(url='https://...', caption='...'))
```

### Template (HSM)

```python
from vonage_messages import WhatsappTemplate, WhatsappTemplateResource, WhatsappTemplateSettings

WhatsappTemplate(
    from_='15551234567',
    to='5511999999999',
    template=WhatsappTemplateResource(
        name='namespace:template_name',
        parameters=['value1', 'value2'],
    ),
    whatsapp=WhatsappTemplateSettings(
        policy='deterministic',
        locale='pt_BR',
    )
)
```

### Sticker

```python
from vonage_messages import WhatsappSticker, WhatsappStickerIdResource, WhatsappStickerUrlResource

# By sticker ID
WhatsappSticker(from_='...', to='...', sticker=WhatsappStickerIdResource(id='sticker-id'))
# By URL
WhatsappSticker(from_='...', to='...', sticker=WhatsappStickerUrlResource(url='https://...'))
```

### Custom (interactive messages, reactions, etc.)

```python
from vonage_messages import WhatsappCustom

WhatsappCustom(
    from_='15551234567',
    to='5511999999999',
    custom={
        'type': 'interactive',
        'interactive': {
            'type': 'button',
            'body': {'text': 'Choose an option:'},
            'action': {
                'buttons': [
                    {'type': 'reply', 'reply': {'id': '1', 'title': 'Option 1'}},
                    {'type': 'reply', 'reply': {'id': '2', 'title': 'Option 2'}},
                ]
            }
        }
    }
)
```

### Mark as Read / Revoke

```python
# Requires api_host='api-eu.vonage.com' in HttpClientOptions
client.messages.mark_whatsapp_message_read('MESSAGE_UUID')
client.messages.revoke_rcs_message('MESSAGE_UUID')
```

---

## RCS

```python
from vonage_messages import RcsText, RcsImage, RcsVideo, RcsFile, RcsCustom

RcsText(from_='YOUR_SENDER_ID', to='5511999999999', text='Hello via RCS!')
RcsImage(from_='...', to='...', image={'url': 'https://example.com/img.jpg'})
```

---

## Messenger (Facebook)

```python
from vonage_messages import MessengerText, MessengerImage, MessengerAudio, MessengerVideo, MessengerFile
from vonage_messages import MessengerOptions, MessengerResource

# Text message with category/tag
MessengerText(
    from_='YOUR_PAGE_ID',
    to='RECIPIENT_PSID',
    text='Hello via Messenger!',
    messenger=MessengerOptions(category='message_tag', tag='ACCOUNT_UPDATE'),
)

# Image
MessengerImage(
    from_='YOUR_PAGE_ID',
    to='RECIPIENT_PSID',
    image=MessengerResource(url='https://example.com/image.jpg'),
)
```

---

## Viber

```python
from vonage_messages import ViberText, ViberImage, ViberVideo, ViberFile
from vonage_messages import ViberOptions

ViberText(
    from_='YOUR_VIBER_SENDER',
    to='5511999999999',
    text='Hello via Viber!',
    viber_service=ViberOptions(
        category='transaction',     # or 'promotion'
        ttl=600,
        type='string',
    )
)
```

---

## Inbound Message Webhook Payload (common fields)

When Vonage receives a message, it POSTs to your inbound URL:

```json
{
  "channel": "whatsapp",
  "message_uuid": "aaaaaaaa-bbbb-cccc-dddd-0123456789ab",
  "to": "15551234567",
  "from": "5511999999999",
  "timestamp": "2024-01-01T12:00:00.000Z",
  "message_type": "text",
  "text": "Hello!",
  "profile": {
    "name": "User Name"
  }
}
```

For images/files, the payload includes a `url` field to download the media.
