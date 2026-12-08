# Security

Atlas acts on people's files, accounts and API keys, so we treat security reports as the top priority.

## Reporting a vulnerability

Please **don't open a public issue**. Use GitHub's private reporting instead: the repository's
**Security** tab, then **Report a vulnerability**. Include what you found, how to reproduce it, and what
an attacker could do with it.

We aim to acknowledge reports within 3 working days and to ship a fix or mitigation for confirmed
high-severity issues within 30 days. We'll credit you in the release notes unless you'd rather we didn't.

## Supported versions

Until 1.0, only the latest release gets security fixes.

## What's in scope

The things most worth testing:

- **The local app (desktop mode).** It listens on 127.0.0.1, so any website in the user's browser can send
  it requests. It must refuse requests from other origins and hosts (DNS rebinding), and it needs the
  one-time launch token or the app-lock passphrase before it opens a session.
- **Laptop tools.** File tools must stay inside the allowed folder, never touch hidden or system folders or
  Atlas's own data, and destructive actions must need the user's approval.
- **Tool and model output.** Prompt injection through tool descriptions, file contents, web pages or emails
  that leads to actions the user didn't approve.
- **Accounts on a shared computer** (`ATLAS_SINGLE_USER=false`). One person reaching another's chats, runs,
  keys or connections; authentication and sessions.
- **User-supplied URLs.** MCP servers, OpenAPI specs and model endpoints used to reach something the user
  didn't choose.
- **Stored secrets.** API keys and OAuth tokens are encrypted at rest; any way to read them back in plain
  text is in scope.

Out of scope: denial of service by flooding your own local instance, and anything that requires an
attacker who already controls your OS user account. They can read Atlas's data folder and ask the OS
keychain for its keys, as any program running as you can. A copy of the data folder alone (a backup
without `--with-keys`, a synced folder, a stolen disk image of that folder) shouldn't reveal saved API keys
or app tokens; if it does, that's in scope.
