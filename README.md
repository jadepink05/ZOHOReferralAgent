# Firm Referral Agent

Reads the referral alias mailbox, extracts referrals with AI, matches Contacts, Accounts
and Deals in Zoho, creates Referral records, and creates or reuses a Referring Partner.
It never creates Contacts, Accounts, Leads or Deals, and it only reads Deals. This code
sets each Referral's Outcome and Referral owners from the Deals linked to it, and keeps the
Referring Partner summary fields up to date (no Zoho workflow is needed for any of these).
Runs as a Docker container (Azure Container Apps Jobs).

## Who is who
| In the email | Becomes in Zoho |
| --- | --- |
| From a firm or affiliate address (INTERNAL) | Staff wrote or forwarded it. They are the firm owner, a Zoho USER (also written to Partner Owner (user) and the standard record owner). Never the partner. If they are not a Zoho user (e.g. an affiliate forwarder), the first internal To, then Cc, person who is a Zoho user is the owner. |
| From any other address (EXTERNAL) | The partner wrote directly. The From person (name + email) IS the partner. The owner is the first internal To/Cc person who is a Zoho user; if none, the owner fields stay empty. The client comes from the body. |
| The partner named in the email trail | Contact found by exact email goes in the partner Contact lookup. Its Account goes in the partner organisation (Account) lookup. |
| The client named in the email trail | Same: client Contact lookup, client Account lookup. |
| Nothing found in Zoho | The person, email and organisation are kept as text in the "unmatched" fields until the daily retry finds them. |
| Firm owners (several allowed) | Internal From person, plus every owner the AI finds named in the email (email must appear in the email, or name must exactly match one active Zoho user). If nobody is found: first internal To, then Cc, person who is a Zoho user. Once Deals are linked, the Referral owners are the Deals' owners (field(s) in ZOHO_DEAL_FIELD_OWNERS) and nothing else, so a Referral has more than one owner only when it has more than one Deal; the From person stays only if no Deal has an owner. Written to Referral owners as a multi-user list; the record owner gets the first. The deal tracker address and the alias mailbox are never owners. |
| The same referral again | The same partner referring the same client again inside DUPLICATE_WINDOW_DAYS (default 14) is one Referral, whatever the conversation, so a resend or two staff forwarding the same email do not create a second one. The stored key is the partner and client identity plus the first Referral Date. |
| Staff writing the email themselves | Still a referral when the body names both a partner (an email, or a name with an organisation) and a client. If the body names a client but no partner, it is skipped with the reason `partner or client missing`, because staff are never the partner. |
| A client with no partner named | When staff introduce a client and no partner is named (for example "please get in touch with Asha B"), an Incoming Referral is still saved. The partner fields stay empty and the name reads "(partner not named)". Nothing is created in Referring Partners. If a later email names the partner for the same client inside DUPLICATE_WINDOW_DAYS, that partner is filled into this Referral instead of a second one being created. Set ALLOW_MISSING_PARTNER=false to skip these emails instead. Outgoing referrals and emails with no client are always skipped. |
| A Deal for the client | Linked when the client Contact matches (Account-only matches need the same Deal Owner as the From person), created in the date window, and not already linked. A Deal with the same owner is preferred. |

## How each field is filled
| Referral field (key) | Filled from |
| --- | --- |
| Referral Owners (`owner`, multi-user) | See "Firm owners" above |
| Partner Owner | In your layout this is the standard Owner field (`record_owner`), so it gets the first owner. `partner_user` is off. |
| Referring Partner (`partner_account`) | Partner Contact's Account, else exact Account name match on the organisation in the email |
| Referred Client (`client_account`) | Client Contact's Account, else exact Account name match |
| Partner Owner1 (`partner_contact`) | Partner Contact, exact email match |
| Client Owner (`client_contact`) | Client Contact, exact email match |
| Partner / Client person, email, organisation unmatched | Text from the email, only when the matching lookup is empty |
| Related Deals (`deal`) | 1) client Contact's Deals, 2) client Account's Deals (owner must match unless the deal tracker address was in To/Cc), 3) Deals whose name contains the client organisation / person name (owner must match). Inside the date window, not already linked, same-owner Deal preferred. |
| Practice Areas (`practice_areas`) | Copied from the linked Deal's Practice Areas field |
| Referral owners after a Deal is linked | Exactly the Deals' owners, no duplicates. The daily sync keeps them in step if a Deal's owner changes. |
| Client Contact / Account, when still empty | Filled from the linked Deals when they all agree on one Contact or one Account. A matched client is never overwritten. Deals have no partner field, so the partner is never filled from them. |
| Outcome | See "Outcome rules" below |

## Outcome rules
Set by this code, for Incoming referrals only, once Deals are linked. It is decided only when
every linked Deal is closed:

| Linked Deals | Outcome |
| --- | --- |
| None yet | Open at creation, unchanged afterwards |
| Any Deal still in play | Open |
| All Closed Won (WON_DEAL_STAGES) | Converted |
| All Closed Lost or Closed Lost to Competition (LOST_DEAL_STAGES) | Lost |
| All closed, some won and some lost | Converted by default (MIXED_DEAL_OUTCOME=won, or lost, or open) |
| Outgoing referral | Not Tracked, never changed |

It is re-evaluated on every `retry` and `stats` run, so a reopened Deal moves a Converted
Referral back to Open. The words come from OUTCOME_OPEN, OUTCOME_CONVERTED, OUTCOME_LOST and
OUTCOME_NOT_TRACKED and must exist in the Zoho Outcome dropdown (`check_zoho.py` checks).

## Jobs
| Command | When | What it does |
| --- | --- | --- |
| `python run.py poll` | every 5 minutes | reads the alias mailbox, saves Referrals, links Deals and the partner, refreshes partner stats |
| `python run.py retry` | daily | links Contacts, Accounts and Deals that appeared later, then refreshes Outcome, owners and client from the Deals, then partner stats |
| `python run.py stats` | on demand | refreshes Outcome, owners and client from the Deals, then partner stats |

## Test on your own PC (Windows PowerShell; on Mac/Linux use python3 and source .venv/bin/activate)
1. Install Python 3.12 (tick "Add python to PATH"). Docker Desktop is only needed for step 9.
2. Unzip, open PowerShell in the folder:
       py -m venv .venv
       .venv\Scripts\Activate.ps1
       pip install -r requirements.txt
3. Run the unit tests (no network, no accounts needed):
       python -m unittest discover -s tests -v
4. Zoho credentials: in the API console of the account that owns your modules, create a
   Self Client, generate a code with these scopes, then exchange it once for a refresh token:
       ZohoCRM.modules.contacts.READ,ZohoCRM.modules.accounts.READ,ZohoCRM.modules.deals.READ,
       ZohoCRM.modules.custom.ALL,
       ZohoCRM.users.READ,ZohoCRM.coql.READ,ZohoCRM.settings.fields.READ
5. Copy `.env.sample` to `.env` and fill the Zoho values and ONE AI provider. Leave the
   Graph (mailbox) values blank for now.
6. Check Zoho and get the field API names:
       python tools/check_zoho.py
   It lists every field with its type and, for lookups, the module it points to. Every
   field the code uses must say OK. NOT FOUND: put the real API name in .env as
   ZOHO_FIELD_<KEY> or ZOHO_PARTNER_FIELD_<KEY>. CHECK: the field exists but is a
   different kind than the code expects (for example Referring Partner pointing to
   Contacts, not Accounts). Fix the field in Zoho or the key in .env.
7. In Zoho create test data: a partner Contact (rahul.sharma@abclegal-example.com) and a
   client Contact (meera.shah@xyz-example.com), each with an Account, and one Deal whose
   Contact Name is the client and whose owner is YOU, created today.
8. Dry run one sample email (writes nothing):
       python tools/try_email.py tools/sample_incoming.txt --from you@yourdomain.com
   Check the AI extraction, the Contact and Deal links, and the Outcome. Then add `--save`
   to write one Referral, and run it again: the second run must say `exists`. Delete the
   test Referral in Zoho afterwards. INTERNAL_DOMAINS decides
   whether --from is staff (owner) or a partner writing directly (use --from-name and --cc
   to test the external case and the owner fallback).
9. Docker (the same image that goes to Azure):
       docker build -t referral-agent .
       docker run --rm --env-file .env referral-agent python run.py retry
10. Only then set up the mailbox (Graph) and run `python run.py poll`.

## Settings
| Group | Settings |
| --- | --- |
| Zoho | ZOHO_CLIENT_ID, ZOHO_CLIENT_SECRET, ZOHO_REFRESH_TOKEN, ZOHO_ACCOUNTS_DOMAIN, ZOHO_API_DOMAIN, ZOHO_REFERRALS_MODULE, ZOHO_REFERRING_PARTNERS_MODULE, ZOHO_FIELD_<KEY>, ZOHO_PARTNER_FIELD_<KEY> |
| AI, OpenAI | AI_PROVIDER=openai, OPENAI_API_KEY, OPENAI_MODEL (exact model ID from OpenAI's models page) |
| AI, Azure OpenAI | AI_PROVIDER=azure, AZURE_OPENAI_ENDPOINT, AZURE_OPENAI_DEPLOYMENT, AZURE_OPENAI_API_VERSION, AZURE_OPENAI_API_KEY |
| AI, Gemini | AI_PROVIDER=gemini, GEMINI_API_KEY, GEMINI_MODEL |
| Mailbox | GRAPH_TENANT_ID, GRAPH_CLIENT_ID, GRAPH_CLIENT_SECRET, REFERRAL_MAILBOX |
| Deals (read only) | ZOHO_DEAL_FIELD_PRACTICE_AREAS, ZOHO_DEAL_FIELD_OWNERS (comma separated user field API names, default Owner) |
| Tuning | INTERNAL_DOMAINS, DEAL_TRACKER_ADDRESSES, DEAL_DAYS_BEFORE, DEAL_DAYS_AFTER, DUPLICATE_WINDOW_DAYS, ALLOW_MISSING_PARTNER, LOOKBACK_MINUTES |
| Outcome | WON_DEAL_STAGES, LOST_DEAL_STAGES, MIXED_DEAL_OUTCOME (won, lost or open), OUTCOME_OPEN, OUTCOME_CONVERTED, OUTCOME_LOST, OUTCOME_NOT_TRACKED |
| Linking modules | ZOHO_DEAL_LINKING_MODULE, ZOHO_DEAL_CHILD_LOOKUP, ZOHO_DEAL_LINK_PARENT_LOOKUP, ZOHO_PARTNER_LINK_PARTNER_LOOKUP, ZOHO_PARTNER_FIELD_REFERRALS_RELATED_LIST (differ per org; read them from Zoho's field metadata) |

If the same key appears twice in `.env`, the first one wins. Never commit `.env`.

Restrict the Graph app to the alias mailbox only (Exchange RBAC for Applications or an
application access policy). Do not set temperature, top_p or top_k; newer models reject
or ignore them.

## Deploy (Azure Container Apps Jobs)
1. Push the image to Azure Container Registry.
2. Create two jobs from the image, trigger type Schedule:
   - poll:  cron `*/5 * * * *`, command `python run.py poll`
   - retry: cron `0 21 * * *` (UTC, about 2:30 am IST), command `python run.py retry`
   Parallelism 1, replica timeout a few minutes, retries 0.
3. Put every setting in the job as a secret or environment variable (Key Vault reference
   for secrets). Never bake .env into the image.
4. Send logs to Log Analytics. A failed run exits with code 1.
A run that outlasts 5 minutes can overlap the next one. The Source Key prevents duplicate
records, but the AI call could be paid for twice.

## Known limits
- If one referral in a multi-client email fails and another saves, the failed one is not
  retried (the message is then treated as processed).
- A referral links every unlinked Deal of the client inside the date window (up to 10),
  preferring Deals owned by its owners.
- Referral Name has no duplicate suffix.
- Mailbox read uses a lookback window plus the Source Message ID check, not Graph delta.
- COQL lookup syntax (Contact_Name = 'id', Account_Name = 'id') and the upsert duplicate
  check on a custom unique field need confirming against your org.
- The deal tracker flag is stored only if you add a checkbox on Referrals and set
  ZOHO_FIELD_TRACKER_MARKED to its API name; without it the daily retry uses the strict
  owner rule. The proposal tool fills the Deal from the email trail with no ID the agent
  can match on, so Deals are matched by Contact / Account / name, and the daily retry
  picks up Deals the tool creates after the referral email.
- Practice Areas is copied as the Deal returns it. If the Referrals field becomes a
  multi-select lookup later, the write format needs a linking-module setting that is not
  built yet.
- Zoho's COQL cannot read or filter multi-value fields (Related Deals, Referral owners),
  so the retry runs one simple query per condition and reads each Referral's owners with
  a separate request.
- One Referral per client person; the client and partner Accounts are single lookups. A
  client group with Deals on several Accounts is linked through the client Contact.
- Name-based Deal matching (step 3) is a contains-match on Deal Name; keep an eye on
  short or common organisation names (the code ignores terms under 4 characters).
- Domain rule: any non-internal From is treated as the partner, even if it is really a
  client or a third party writing in. Internal people returned by the AI as partner or
  client are dropped. Subdomains of an internal domain count as internal.
- The Referring Partners module has one record per partner Account. A partner with no
  Account is matched by its Partner Email (Unmatched), taken from the partner named in
  the email trail. The first From person becomes its Partner Owner and is not changed
  afterwards. The daily retry does not yet upgrade a partner record when its Account
  appears later.
- Field API names in config.py are guesses from the labels, and the field type names used
  by check_zoho.py (lookup, userlookup, multiselectlookup, text, email, date) should be
  confirmed on the first run.
- No output token cap is set on the AI call, so reasoning tokens are billed as the model
  chooses. Watch the first week of usage.
- Emails the AI cannot place (Unclear direction, no partner or client) are only logged.