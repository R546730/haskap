# Experiments

Haskap's **Experiments** are features of Haskap itself that are still being shaped. They are
hidden until you install them, and you can turn them off again at any time. No install size
includes them ([Install sizes](../install/sizes.md)).

## What they are

There are two now:

- **Crews.** Share a conversation with people you trust, each on their own Haskap, over an
  end-to-end encrypted connection. Plan together, and run steps on a teammate's Haskap under
  their own controls ([Crews](crews.md)).
- **Voice calls in a group chat.** Talk with Haskap and the agents in a conversation by voice.
  Each reply is said aloud as it is made, you can talk over a member to stop it, and the call's
  stage shows what a member shares: a drawing, slides, a picture from the Library or a report.
  An approval or a run change you say is said back to you first and done only on your yes, with
  the same approval mode and limits as the buttons in the chat.

## Installing them

- **Desktop app:** the install-size step of the first start offers them with a checkbox,
  **Also install the Experiments**.
- **From source:** `./setup.sh --experiments` adds them, beside any size.
- **Later:** **Settings > System > Experiments** installs them.

Installing them downloads the voices calls speak with and the tools a call's stage draws and
shows slides with (about 240 MB). Crews needs no download of its own.

## Turning them off

**Settings > System > Experiments** turns them off. Until they are installed, and after
**Turn off**, Haskap shows neither: no Crews section in Settings, no **Make it a crew**, no voice
call button, and their routes refuse. Help does not talk about them either. Turning them off
keeps what was downloaded, so turning them on again is at once.

## New features start here

Every new feature of Haskap itself starts as one of the Experiments, beside Crews and voice
calls, and moves out only when the Haskap team decides it is ready. New or updated catalog
entries and fixes never go here: every entry works as it does without Haskap, so none of its
features is held back. [AGENTS.md](../../AGENTS.md) says how a feature is put under the
Experiments.
