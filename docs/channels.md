# Messaging channel integration

> Connect an external messaging platform to an Agent or an Assistant by
> configuring platform authorization, message routing, app or bot permissions,
> and credentials.

Open **Console → Triggers → New trigger** to see the messaging platforms
installed in this AstraBox deployment. Each installed adapter supplies its own
setup link and configuration fields.

| Layer | Responsibility |
| --- | --- |
| Messaging platform | Owns the app or bot identity, permission settings, and event subscriptions. |
| Messaging adapter | Maintains the product connection and translates connection state, messages, and events into a common protocol. |
| AstraBox | AstraBox stores the messaging trigger and its write-only credentials, maps each external conversation to a Session, and records Agent work and reply delivery. |

## Platform authorization and message routing

AstraBox messaging triggers have three independent configuration dimensions:

| Dimension | Problem it solves | Configuration |
| --- | --- | --- |
| Platform authorization | How the app or bot obtains permission to send and receive messages. | Credentials and settings from the messaging platform. |
| Message routing | Which Agent or Assistant and Session should be used for an inbound message. | The target selected on the trigger and the external conversation reported by the platform. |
| Execution identity | Which AstraBox account runs and owns the conversations. | **Run messages as** for Agent triggers; the owner's account for Assistant triggers. |

The credentials entered for a messaging platform authorize the app or bot
connection. They do not authenticate a participant as an AstraBox user. The
execution account follows **Run messages as**: an Agent trigger defaults to the
Agent's creator when the adapter supports that mode. The Agent's creator,
assigned administrators and platform administrators can select another
supported mode. An Assistant trigger always
runs as its owner. Configure the bot's visibility and platform permissions for
the intended audience, and list who may send messages under **Allowed senders**
when only some accounts should reach it.

## Connect a messaging platform

The flow is the same for every installed messaging platform:

1. **Create the trigger:** open **Console → Triggers → New trigger**, select
   the Agent or Assistant, then select the messaging platform.
2. **Create the app or bot:** use the official developer console linked from
   the AstraBox form.
3. **Configure permissions and events:** allow the app or bot to receive the
   intended messages and send replies. Select the connection mode required by
   that platform, such as a long-lived connection or webhook.
4. **Enter the credentials:** complete the fields shown in AstraBox and create
   the trigger. The installed adapter defines the fields, and credentials are
   write-only.
5. **Complete callback configuration when shown:** if the trigger detail page
   displays a callback URL, copy it into the messaging platform's event or
   webhook settings. Add the app or bot to the intended conversation, then
   send a message.

:::note
Callback-based integrations depend on the public AstraBox address shown when
the trigger is created. If that address changes, update the callback URL in the
messaging platform before receiving more messages.
:::

## Message routing

### Fixed Agent or Assistant

Every messaging trigger belongs to one Agent or one Assistant. All inbound
messages accepted by that trigger run the selected target. A trigger on an
Assistant is managed only by the Assistant's owner and always runs as the
owner; see [Assistants](assistants.md#triggers).

### Allowed senders

**Allowed senders** lists the accounts whose messages a trigger accepts, one
per line. Use the exact sender identity format and example shown by the selected
adapter. For example, Satori's Telegram adapter uses `telegram:123456789`, while
Generic JSON webhook uses the request's `sender` value, such as `user123`.
Do not add or remove a platform prefix yourself.

An empty list accepts every account the platform delivers. A message from an
account outside a non-empty list is ignored: it starts no work and is not
included as context in later replies. A trigger on an Assistant must list the
owner's account, because a bot's direct messages are open to anyone who finds
it.

By default the channel also receives results when a background task wakes
the Agent. In an `agent_decided` group the Agent chooses what to share.
Scheduled notifications addressed to the channel still go there directly.

### Run messages as

**Run messages as** decides whose AstraBox account a trigger's messages run
as. That account owns the conversations, supplies their connectors, and sees
them in the console. The target Agent's creator, assigned administrators and
platform administrators can change it:

| Setting | Messages run as |
| --- | --- |
| The Agent's creator | The account that created the Agent. The default when the adapter supports this mode. |
| One chosen account | The identity-provider user ID entered under **Execution account user ID**. |
| Each sender's linked account | The account a platform administrator linked to the sender under **Linked accounts** on the trigger's page. |

Assistant triggers always use their owner's account and cannot select another
execution mode.

Agent managers may select their own execution account; assigning another account
requires a platform administrator. Permission to change this policy does not
grant a sender's account or connectors.
Account linking remains administrator-controlled, provider restrictions still
apply, and an installed execution-identity validator checks each saved choice.
API clients read the selected Agent's editing capability from
`GET /api/v1/channel-providers?agent_id=<id>`; an Agent the caller cannot manage
returns 404.

With each sender's linked account, every sender holds their own conversation
with the Agent, even in a shared room, and the Agent's access settings apply
to each linked account. AstraBox tells a sender why a message was not
answered, and never answers it as anyone else, when:

- the sender has no linked account;
- the linked account may not use the Agent;
- the message replies to another account's conversation, or presses a button
  that conversation showed.

Some platforms run only as linked accounts because their work belongs to a
person; their triggers offer no other setting.

### When the Agent answers

**Response policy** decides which messages start a turn. A channel that retains
context can also include earlier messages when the next turn starts.

| Policy | Answers |
|---|---|
| Answer every message (`all`) | Every message |
| Only when addressed (`mentions`) | Direct messages, mentions and replies to the Agent |
| Model decides after participation (`participated`) | As `mentions`; in a topic the Agent has answered, a model also judges each ordinary message |
| Model decides proactively (`proactive`) | As `mentions`; a model also judges every ordinary message |
| Agent decides when to reply (`agent_decided`) | Ordinary group messages and group @mentions run the Agent. It chooses whether to speak through `reply_to_channel`. |

`participated` and `proactive` use a model to decide, guided by the trigger's
**Decision instruction**, which says when the Agent should speak. They need the
title model or a judge your deployment installs; see
[Channel response judges](providers/channel-response.md).

With `agent_decided`, the Agent can investigate or update a record silently.
An @mention tells it who was addressed. Ordinary output stays in the Session
and opens no typing indicator or placeholder in the group. Only text passed
to `reply_to_channel` is queued for delivery at the end of the turn. If the
Agent repeats the same text in one reply, the group receives that text once.
The Satori adapter quotes the question for that reply, even when the first
message in the conversation received no answer. Direct
messages, replies to the Agent without an @mention, and interactive actions
keep their existing behavior.

The same group rule applies when you send a message from the Session console
or a background task wakes the Agent without a new message. You can see each
step in the console. The group sees no progress, even if the work takes
several turns or you cancel it. For example, the Agent can check a build
four times and call `reply_to_channel` once with the final result.
The platform uses the group policy from the most recent channel turn when
the response starts. A queued message or a later policy edit cannot change
what that response publishes on retry.

#### Group message template

Select **Agent decides when to reply** and edit **Group message template**.
Start from the default or write the task and speaking rules in your own words.
Type `/` or choose **Insert variable**. **Preview** uses sample messages and
lets you toggle mentions and history without contacting the group.

| Variable | Value |
|---|---|
| `{{message}}` | Original message. Required exactly once. |
| `{{participant}}` | Sender as reported by the channel. |
| `{{mention}}` | Whether the sender mentioned the Agent. |
| `{{timestamp}}` | Message time supplied by the channel. |
| `{{context}}` | Earlier messages selected for this turn, oldest first. Use at most once. |

The complete template fits in 4,000 characters. A line whose variables are
all empty disappears along with its label. Inserted values are treated as
text. Files travel separately. **Restore default** saves
`channel_prompt_template: null`. In the CLI, pass an empty string to
`--channel-prompt-template` to reset it.

**One-time upgrade for existing triggers.** Move any task in `prompt_prefix`
and speaking rules in `response_instruction` into one `channel_prompt_template`.
Describe when to call `reply_to_channel` in ordinary language. Remove requests
for a `respond` flag. A nonempty old field blocks this policy until corrected.
Update all three fields together with
`PUT /api/v1/admin/agents/{agent_id}/deployments/{deployment_id}`.

```json
{
  "attention_policy": "agent_decided",
  "prompt_prefix": "",
  "response_instruction": null,
  "channel_prompt_template": "Update issue records silently. Call reply_to_channel only for a question addressed to you.\n{{context}}\n{{participant}} ({{mention}})\n{{message}}"
}
```

#### Attachments and recalls

When the channel sends the original message and permission to process it
separately, the files come from the original message. A follow-up question
can carry files from the selected history, then its own files. A retry keeps
that order and skips files from withdrawn messages.

When a channel reports the same deletion more than once, the platform keeps
the first recall time and queues at most one notice. A message withdrawn before Session acceptance
does not start a turn. If work is pending or running, the platform queues a
private notice. A later `reply_to_channel` call returns `status: recalled`,
`recorded: false` and `retryable: false`. Delivery also checks for recalls
before sending a queued reply. A recall cannot undo completed tool actions or
posts the channel has already accepted. Message edits do not automatically
replace an accepted input or run the Agent again.

### Conversation mapping

After platform authorization is complete, message routing works as follows:

1. A user sends a message in a direct conversation, room, channel, or thread.
2. The adapter verifies and normalizes the platform event.
3. AstraBox durably claims the platform message so duplicate delivery does not
   run the Agent twice.
4. The stable external conversation identifier creates or reuses a Session for
   the selected Agent or Assistant.
5. The Agent handles the message, and AstraBox records reply delivery back to
   the messaging platform.

Direct conversations, rooms, channels, and threads use the stable identifiers
provided by the messaging platform. Those identifiers are separate from
AstraBox authentication and resource ownership.

Archiving the Session in the console ends it for the messaging conversation
as well. The next message from that conversation starts a new Session under
the same trigger and execution account; the archived Session keeps its
history.

:::warning
The Agent or Assistant bound to a messaging trigger cannot be changed after
creation. To route the platform connection elsewhere, create a new trigger.
:::

### Images and files

Images and files a participant sends with a message reach the Agent with that
message, and so do those of earlier messages the reply quotes as context. Each
file is written into the conversation's workspace at
`uploads/{input id}/{file name}`, and the message names those paths. An image is
also given to the model as an image when the Agent's engine accepts image input
and the file is PNG, JPEG, GIF or WebP; otherwise the Agent receives it as a file
only.

An ordinary channel file can be up to **25 MiB** by default. For a 50 MiB
limit, set `ASTRABOX_CHANNEL_FILE_MAX_BYTES=52428800` in `containers/.env`
and recreate the server containers. For a direct server process, run
`astrabox serve --channel-file-max-bytes 52428800`. Use the same setting
on every replica. Choose a positive byte count up to 262144000 that fits
the server, database and workspace. Files stay in the database for the
life of the Session. Channel images keep their 25 MiB limit. This setting
does not affect voice input, Satori `upload.create` or other uploads.
For files over 64 MiB the PostgreSQL role needs access to its built-in
large object functions. AstraBox creates and removes the temporary object
in the same transaction that stores the file.

The current message and its selected history share **10 attachments and
250 MiB**. Newer files get priority. Files that fit appear in their original
order. The adapter receives the available byte budget for each download.
AstraBox checks the actual bytes even if the sender omitted the size or
reported a smaller file.

AstraBox reads a file through the adapter that delivered the message, under the
Satori proxy rule: an adapter's own `internal:` links, or links under a prefix
the adapter registered (for Discord, its CDN). A file it cannot read, or one
over the limit, is not dropped silently: the message tells the Agent which file
it could not fetch and why. Audio and video stay links in the message text.

### Questions and approvals

When the Agent asks a question or needs approval before it continues, the
conversation receives the reply so far followed by the question and its
numbered options. Participants can answer in any of these ways:

- Press an option's button, on Telegram and Discord.
- Reply to the question's message with an option number, or in their own
  words when the question allows it.
- Send only the option number, or several numbers separated by commas when
  more than one option can be chosen.

The Agent then continues the same task and its reply follows. A form with
several questions asks them one at a time. Any other message means the
participant moved on: AstraBox stops the waiting task and handles the message
as a new request. Answers and button presses must pass the trigger's sender and
execution-account checks. In linked-account mode, a participant cannot answer
another account's conversation.

## Credential integration

Create an app or bot on the corresponding developer platform, configure the
required permissions, obtain its credentials, and enter them in **New
trigger**. The selected adapter supplies the exact non-secret settings and
write-only credential fields.

:::note
Credentials are only written when creating or updating a messaging trigger;
they are never returned in plaintext. Replacing credentials replaces the
complete credential set required by that adapter.
:::

## Configure the app or bot

### Create an app or bot

Open the official developer console from the AstraBox form. Create an app or
bot and give it a distinct identity for this messaging trigger.

### Configure permissions and events

Grant only the message and event permissions needed for the conversations the
Agent should handle. Enable the platform's required event subscription and
connection mode.

### Publish or enable the app

Publish or enable the app as required by the messaging platform. Set its
visibility to the intended organization, workspace, rooms, or users, then add
the bot where it should receive messages.

### Get the credentials

Copy the credential values requested by the AstraBox form. For a
callback-based connection, create the trigger first and then register the
callback URL shown on its detail page.

## Related

- [Automate Agent runs](deployments.md)
- [Trigger an Agent with a webhook](webhooks.md)
- [Credential Vaults](credentials.md)
- [Write a messaging-platform adapter](writing-a-channel-provider.md)
