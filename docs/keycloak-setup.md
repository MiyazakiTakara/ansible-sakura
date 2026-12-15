# Keycloak sign-in for Sakura Reports (issue #41, stage 6)

This guide sets up the Keycloak client and role that the Sakura Reports
viewer uses for "Sign in with Keycloak SSO". It is written for the Keycloak
administration console. It was checked against Keycloak 25.0.6, where
`tests_web/keycloak-live.sh` sets up a throw-away realm exactly as described
here (see "Checked against Keycloak" below). Nothing in this repository
configures a real Keycloak; an administrator does it once, by hand, per realm.

The examples use `https://reports.example.edu` for the viewer's `public_url`
and `https://sso.example.edu/realms/example` for the realm. Replace both.

## What the viewer expects

| Item | Value |
|---|---|
| Protocol | OpenID Connect, Authorization Code flow with PKCE `S256` |
| Client | `sakura-reports`, confidential (client ID and secret, `client_secret_basic`) |
| Redirect URI | exactly `<public_url>/auth/oidc/callback` |
| Scope requested | `openid` (no `offline_access`) |
| Required role | client role `sakura-reports-viewer` of the `sakura-reports` client |
| Where the role is read | the ID token claim `resource_access.sakura-reports.roles` |
| Re-check | every 5 minutes by default (`oidc.recheck_minutes`, 1 to 60), with the refresh token |

The viewer accepts only asymmetric signatures (RS, PS and ES algorithms),
which is what Keycloak uses by default.

## 1. Create the client

In the realm, open **Clients**, then **Create client**.

1. **General settings**
   - Client type: `OpenID Connect`
   - Client ID: `sakura-reports`
   - Name: `Sakura Reports` (shown on the Keycloak sign-in page)
2. **Capability config**
   - Client authentication: **On** (a confidential client)
   - Authorization: Off
   - Authentication flow: tick **Standard flow** only. Leave Direct access
     grants, Implicit flow, Service accounts, OAuth 2.0 Device Authorization
     Grant and OIDC CIBA Grant off.
3. **Login settings**
   - Root URL: `https://reports.example.edu`
   - Home URL: `https://reports.example.edu/reports`
   - Valid redirect URIs: `https://reports.example.edu/auth/oidc/callback`.
     Enter it exactly, with no `*` and no second entry.
   - Valid post logout redirect URIs: leave empty
   - Web origins: leave empty (the viewer calls Keycloak from the server
     only, so no CORS is needed)

Save. Then, on the client's **Advanced** tab, under **Advanced settings**,
set **Proof Key for Code Exchange Code Challenge Method** to `S256` and save.
Keycloak then refuses an authorization request without a PKCE `S256`
challenge.

## 2. Create the role

On the client, open **Roles**, then **Create role**:

- Role name: `sakura-reports-viewer`
- Description: `May read published Sakura reports`

This is a client role. A realm role with the same name, or a role of
another client, is not accepted by the viewer.

### Keep the client's roles to what it needs

The viewer needs exactly one role and reads nothing else from the token.
Keep it that way:

- On the client's **Client scopes** tab, open `sakura-reports-dedicated`,
  then its **Scope** tab, and turn **Full scope allowed** off. Without this,
  Keycloak copies every realm role and every other client's role the user
  holds into the viewer's tokens. With it off, only roles granted to this
  client's scope appear, and the mapper below adds only `sakura-reports`
  roles.
- Do not add other roles to the client's scope, and do not make
  `sakura-reports-viewer` a composite role or part of one: it should grant
  reading reports and nothing else, anywhere.
- Do not give the client a service account (Capability config, step 1),
  and do not grant it any `realm-management` role. The viewer never calls
  Keycloak's admin API.
- Leave the optional client scopes (`offline_access`, `phone`, `address`,
  `microprofile-jwt`) unassigned or optional; the viewer asks only for
  `openid`. The `profile` scope provides `preferred_username`; the
  `email` claim is not used or stored.

## 3. Put the client roles in the ID token

By default Keycloak adds client roles to the access token only. The viewer
reads the ID token, so add a mapper on the client's dedicated scope:

1. On the client, open **Client scopes**, then `sakura-reports-dedicated`.
2. **Configure a new mapper** (or **Add mapper**, **By configuration**), and
   choose **User Client Role**.
3. Set:
   - Name: `sakura-reports roles in ID token`
   - Client ID: `sakura-reports`
   - Token Claim Name: `resource_access.${client_id}.roles`
   - Claim JSON Type: `String`
   - Multivalued: On
   - Add to ID token: **On**
   - Add to access token: On
   - Add to userinfo: Off
4. Save.

To check it, use the client's **Client scopes** tab, **Evaluate**: choose a
user who holds the role and open **Generated ID token**. It must contain:

```json
"resource_access": { "sakura-reports": { "roles": ["sakura-reports-viewer"] } }
```

## 4. Grant access

Prefer a group, so access is managed in one place:

1. **Groups**, **Create group**, for example `sakura-reports-viewers`.
2. Open the group, **Role mapping**, **Assign role**, filter by clients, and
   pick `sakura-reports sakura-reports-viewer`.
3. Add the people who may read reports to the group.

A user signed in without the role sees "Your SSO account has no access to
Sakura Reports" and gets no session.

Assign the role to the group (or users) only. Do not assign it through a
default role or default group, which would give every new realm user access.

## 5. Store the client secret on the viewer host

On the client's **Credentials** tab, keep Client Authenticator at
**Client Id and Secret**, and copy the secret.

The viewer reads the secret from its own file at start. It must not be put
in the configuration file, in the repository, in Ansible variables or on a
command line. The file must:

- be a regular file (not a link, and with no second hard link), owned by
  root or by the viewer's service account;
- have no group or other permissions (`0600` or `0400`);
- sit in directories that only root or the service account can change (no
  directory above it writable by group or others, and none a link), so the
  file cannot be swapped after the check;
- hold the secret on one line (16 to 512 printable characters, no spaces).

One way to write it without leaving the secret in the shell history:

```sh
sudo install -d -m 0750 -o root -g sakura-reports /etc/sakura-reports
sudo sh -c 'umask 077; cat > /etc/sakura-reports/oidc-client-secret'
# paste the secret, press Enter, then Ctrl-D
sudo chown sakura-reports /etc/sakura-reports/oidc-client-secret
```

If the file is missing, readable by others, or malformed, the viewer does not
start. The error names the problem, never the secret.

To change the secret: **Regenerate** on the Credentials tab, write the new
value to the file, and restart the viewer. Sign-ins started before the
restart fail once and work when tried again.

## 6. Configure the viewer

In the viewer's configuration file:

```toml
public_url = "https://reports.example.edu"

[auth]
methods = ["local", "oidc"]   # or ["oidc"] for Keycloak only, ["local"] for local accounts only

[oidc]
issuer = "https://sso.example.edu/realms/example"
client_id = "sakura-reports"                                   # default
client_secret_file = "/etc/sakura-reports/oidc-client-secret"  # default
required_role = "sakura-reports-viewer"                        # default
recheck_minutes = 5                                            # default, 1 to 60
# ca_file = "/etc/ssl/certs/ca-certificates.crt"               # only for a private CA
```

- `issuer` must be exactly the `issuer` value Keycloak publishes at
  `<issuer>/.well-known/openid-configuration`: `https`, the host name Keycloak
  is configured with (its `hostname` option), `/realms/<name>`, and no
  trailing slash. Check it from the viewer host:
  `curl -s https://sso.example.edu/realms/example/.well-known/openid-configuration`.
- Every endpoint in that document must use the same scheme, host and port as
  the issuer. The viewer does not follow HTTP redirects to reach Keycloak.
- `ca_file` is needed only when Keycloak's certificate is signed by a CA the
  system does not trust.
- With `oidc` in `methods`, the `[oidc]` section is required. Without it, the
  section is refused, so a stray section cannot be left behind unnoticed.

The viewer contacts Keycloak only when someone signs in with Keycloak and
for the re-checks. It starts, and local accounts work, while Keycloak is
unreachable.

## Changing the configuration

A Keycloak session in the viewer belongs to the `issuer`, `client_id` and
`required_role` it was granted under (a digest of the three is stored with
it). After a change to any of them and a restart, every earlier Keycloak
session ends at its next request, without contacting Keycloak, and cleanup
removes the rest. Removing `oidc` from `auth.methods` ends all Keycloak
sessions the same way; removing `local` ends all local sessions.

## Sessions and sign-out

- A Keycloak sign-in creates the same viewer session as a local sign-in:
  the same cookie, idle limit and maximum lifetime (`[sessions]`).
- Every `recheck_minutes` the next request uses the refresh token. Keycloak
  answers with new tokens, and the viewer checks the new ID token like the
  first one (signature, issuer, audience, expiry, the same `sub`) and the
  role again. So:
  - removing the role, or the user from the group, ends access at the next
    check, at most `recheck_minutes` later;
  - disabling or deleting the Keycloak user, or ending the user's Keycloak
    sessions (**Users**, the user, **Sessions**, **Sign out**), also ends it
    at the next check;
  - if the check cannot be completed (Keycloak unreachable, an invalid
    answer), the session ends at once ("SSO sign-in could not be
    completed"). Local sessions are not affected.
- The realm's **SSO Session Idle** (Realm settings, Sessions; 30 minutes by
  default) must be longer than `recheck_minutes`. A viewer session that is
  idle in the viewer for longer than SSO Session Idle but shorter than the
  viewer's own idle limit ends at its next check, because Keycloak has ended
  its session.
- If **Revoke Refresh Token** is on in the realm, each check gets a new
  refresh token and the old one stops working. The viewer stores the new one
  and makes only one check at a time per session, so this setting is
  supported.
- When several requests of one session arrive while a check is due, one
  request makes the check and the others wait for its result. A failed check
  deletes the session before the others continue, so none of them is let
  through. A check that succeeds is stored only if the session still exists
  and is still within its limits: a sign-out, or the session's time running
  out, while Keycloak is answering wins.
- **Sign out** in the viewer ends the viewer session only, and never waits
  for Keycloak: it works while Keycloak is down. The Keycloak
  session stays, so "Sign in with Keycloak SSO" on the same browser may sign
  in again without asking for a password, and other applications that use
  the same Keycloak session stay signed in. To end the Keycloak session,
  sign out in Keycloak (the account console, or an administrator in the
  user's **Sessions**). The viewer does not use Keycloak's logout endpoint
  in this stage.

## Protecting refresh tokens and backups

Each viewer session signed in with Keycloak keeps one refresh token in the
account database (`<data_dir>/accounts.sqlite3` and its `-wal` file). The
viewer requires that directory to be `0700` and the files `0600`, owned by
the service account; it refuses to start otherwise. The refresh token is
useless without the client secret (the client is confidential), and the
secret is never written to the database. Still, treat the database as a
credential store:

- Back up `data_dir` only into storage readable by the backup operators
  alone, encrypted at rest, and never in the same place or archive as
  `oidc-client-secret`. Exclude the secret file from routine backups, or
  keep it in the secret store you use for other service credentials.
- Do not copy the database to test systems.
- After restoring an older database, or if a backup may have leaked, end
  the users' sessions in Keycloak (Realm settings, **Sessions**, sign out
  all, or per user) and regenerate the client secret. Every refresh token in
  the copy stops working, and the viewer ends those sessions at their next
  check.
- The refresh token is deleted with its session: at sign-out, when the
  session ends, and by cleanup.

## Keys and signing algorithm

- The viewer reads the realm's signing keys from the published JWKS. It keeps
  them for 5 minutes, and a token signed with a key it has not seen makes it
  fetch the set again (at most once every 30 seconds).
- Every call to Keycloak (discovery, keys, token endpoint) uses HTTPS with
  certificate verification, only on the issuer's own scheme, host and port,
  follows no redirect, and gives up after 1 MiB, 5 seconds without data or
  10 seconds in all. Signature checks are done by PyJWT and cryptography.
- For a key rotation, add the new key provider with a higher priority and
  keep the old key **passive** (not disabled) until the tokens it signed
  have expired. Keycloak publishes a passive key in the JWKS, so sessions
  keep working through the change.
- A key removed from the JWKS is refused within 5 minutes.
- Keep the realm's default signature algorithm at RS256 (or another RS, PS
  or ES algorithm). HS256 and `none` are always refused.

## Identities

A Keycloak user is never linked to a local account: not by user name, not
by e-mail, not by anything else. A Keycloak user named `alice` and a local
account named `alice` are two different people to the viewer. Disabling one
does not affect the other. The sign-in log records the method of every
sign-in (`local` or `oidc`).

The name shown in the viewer is Keycloak's `preferred_username` when it is
1 to 64 plain characters; otherwise a neutral `sso-` name derived from the
user's ID is shown. The viewer stores no e-mail address or other profile
data.

## Checked against Keycloak

`tests_web/keycloak-live.sh <venv python>` starts Keycloak 25.0.6 in a
container on 127.0.0.1 (generated certificate, random admin password,
removed afterwards), creates a realm with refresh-token rotation, the client,
role, mapper and scope as above, and runs `tests_web/test_keycloak_live.py`.
CI runs it in the `keycloak` job. It checks that the ID token carries
exactly `resource_access.sakura-reports.roles = ["sakura-reports-viewer"]`
and no realm role, that Keycloak refuses a request without PKCE `S256` or
with another redirect URI, that a refresh rotates the refresh token (and a
replayed old token ends the Keycloak session), and that removing the role,
disabling the user and ending the user's Keycloak sessions each end the
viewer session at the next check, while the viewer's own sign-out leaves the
Keycloak session in place.

## Troubleshooting

| What the user sees | What to check |
|---|---|
| "Your SSO account has no access to Sakura Reports" | The user lacks the client role, or the ID token mapper (step 3) is missing. Use **Evaluate** to check the ID token. |
| "SSO sign-in could not be completed" at once | The viewer cannot reach Keycloak, the issuer differs from the discovery document, the certificate is not trusted (`ca_file`), or the redirect URI in Keycloak does not match `public_url` exactly. |
| "SSO sign-in could not be completed" after returning from Keycloak | The sign-in took more than 10 minutes, was finished in another browser, the page was reloaded, or the token failed a check (wrong audience, clock skew of more than 30 seconds, wrong client secret). |
| Keycloak shows "Invalid parameter: redirect_uri" | Valid redirect URIs (step 1) must be exactly `<public_url>/auth/oidc/callback`. |
| Signed out after a few minutes | The role or the Keycloak session ended, or Keycloak was unreachable at the re-check. The sign-in log shows `no_role`, `revoked` or `sso_failed`. |
