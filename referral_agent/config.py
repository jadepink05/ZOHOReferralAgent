import os
from dataclasses import dataclass, field

# Zoho API names of the Referrals module fields. These are GUESSES built from
# the field labels. Replace each with the real API name from Zoho
# (Setup > Developer Hub > API Names) via env vars ZOHO_FIELD_<KEY>.
DEFAULT_FIELDS = {
    "name": "Name",
    "direction": "Referral_Direction",
    "outcome": "Referral_Outcome",
    "date": "Referral_Date",
    # Organisations: lookups to ACCOUNTS.
    "partner_account": "Referring_1_Partner",
    "client_account": "Referred_Client_Organisation",
    # The people named in the email trail: lookups to CONTACTS.
    "partner_contact": "Partner_Owner1",
    "client_contact": "Client_Owner",
    # Fallback text, filled only when no Contact / Account was found.
    "partner_contact_u": "Partner_Name",
    "client_contact_u": "Client_Name",
    "partner_email_u": "Partner_Email_Unmatched",
    "client_email_u": "Client_Email",
    "partner_org_u": "Partner_Organisation",
    "client_org_u": "Client_Organisation",
    # Firm side: Zoho USER fields, set from the email's From person.
    "owner": "Referral_owners",       # MULTI-user field: written as a list
    # Your layout has no separate Partner Owner user field: the label "Partner Owner" is
    # the standard Owner field (record_owner below), so this key is off.
    "partner_user": "",
    # Standard record owner. Set to the same user so the record is visible to them.
    "record_owner": "Owner",
    # Referral-to-Deal is a multi-select lookup in Zoho.
    "deal": "Related_Deals",
    "message_id": "Source_Message_ID",
    "conversation_id": "Conversation_ID",
    "source_key": "Referral_Source_Key",
    # Copied from the linked Deal's practice areas (field you add on Referrals).
    # Set ZOHO_FIELD_PRACTICE_AREAS to empty if Zoho already fills it itself.
    "practice_areas": "Practice_Areas",
    # Optional checkbox on Referrals: set when the deal tracker was marked on the email,
    # so the daily retry can use the relaxed Deal rule too. Empty = off.
    "tracker_marked": "",
}
# Set a ZOHO_FIELD_<KEY> variable to an empty value to switch a field off.

# These API names were read from the Referring_Partners module metadata in Zoho.
DEFAULT_PARTNER_FIELDS = {
    "name": "Name",
    "account": "Account",
    "email_u": "Partner_Email_Unmatched",
    "org_u": "Partner_Organisation_Unmatched",
    "owner": "Owner",                  # label "Partner Owner": the firm relationship owner
    "referrals": "Referrals",
    # The lookup field generated in the multi-select lookup's linking module.
    "referral_link": "Referrals",
    "referrals_related_list": "Referrals14",
    # Multi-line text on Referring Partners: practice areas of all its referrals, one per
    # line, merged and never removed. Off until the field exists.
    "practice_areas": "",
    # Summary fields the agent keeps up to date from the partner's linked Referrals and
    # their Deals. Set one to empty (ZOHO_PARTNER_FIELD_<KEY>=) to switch it off.
    "total_referrals": "Total_Referrals",
    "total_deals": "Total_Deals",
    "converted_deals": "Converted_Deals",
    "won_deal_value": "Won_Deal_Value",
    "last_referral_date": "Last_Referral_Date",
    "deals_summary": "Deals_Summary",
}

# Fields READ from the Deals module (the agent never writes to Deals).
DEFAULT_DEAL_FIELDS = {
    # Off until the Practice Areas field exists on Deals (a missing field breaks the Deal
    # query). Then set ZOHO_DEAL_FIELD_PRACTICE_AREAS=<API name>.
    "practice_areas": "",
    # Comma separated API names of the user field(s) on Deals that hold the firm
    # owners. Their users are added to the Referral owners after a Deal is linked.
    "owners": "Owner",
}

DEFAULT_DEAL_LINKING_MODULE = "Referrals_X_Deals"

# Values of the Referral Outcome dropdown. The agent sets Open when it saves an Incoming
# referral, Not Tracked for an Outgoing one, and later moves an Incoming one to won or
# lost from the stages of its linked Deals. Override with OUTCOME_OPEN, OUTCOME_CONVERTED,
# OUTCOME_LOST and OUTCOME_NOT_TRACKED if the dropdown uses other words.
DEFAULT_OUTCOME_VALUES = {"open": "Open", "won": "Converted", "lost": "Lost",
                          "not_tracked": "Not Tracked"}
DEFAULT_DEAL_CHILD_LOOKUP = "Related_Deals"


def _fields_from_env():
    return {k: os.getenv(f"ZOHO_FIELD_{k.upper()}", v) for k, v in DEFAULT_FIELDS.items()}


def _deal_fields_from_env():
    return {k: os.getenv(f"ZOHO_DEAL_FIELD_{k.upper()}", v) for k, v in DEFAULT_DEAL_FIELDS.items()}


def _partner_fields_from_env():
    return {
        k: os.getenv(f"ZOHO_PARTNER_FIELD_{k.upper()}", v)
        for k, v in DEFAULT_PARTNER_FIELDS.items()
    }


@dataclass
class Config:
    zoho_client_id: str = ""
    zoho_client_secret: str = ""
    zoho_refresh_token: str = ""
    zoho_accounts_domain: str = "https://accounts.zoho.in"
    zoho_api_domain: str = "https://www.zohoapis.in"
    zoho_api_version: str = "v8"
    referrals_module: str = "CustomModule1"
    fields: dict = field(default_factory=lambda: dict(DEFAULT_FIELDS))
    referring_partners_module: str = "Referring_Partners"
    partner_fields: dict = field(default_factory=lambda: dict(DEFAULT_PARTNER_FIELDS))
    deal_fields: dict = field(default_factory=lambda: dict(DEFAULT_DEAL_FIELDS))
    deal_linking_module: str = DEFAULT_DEAL_LINKING_MODULE
    deal_child_lookup: str = DEFAULT_DEAL_CHILD_LOOKUP
    # Hidden linking module behind Referring Partners.Referrals (from the field metadata).
    partner_linking_module: str = "Referring_X_Referrals"
    partner_link_partner_lookup: str = "Referring_Partners"
    partner_link_referral_lookup: str = "Referrals"
    # Parent (Referral) lookup inside the Referrals_X_Deals linking module.
    deal_link_parent_lookup: str = "Referrals"
    # Deal stages that count as converted / won for the partner summary.
    won_stages: tuple = ("Closed Won",)
    # Deal stages that count as lost, and the Outcome dropdown values (see above).
    lost_stages: tuple = ("Closed Lost", "Closed Lost to Competition")
    outcome_values: dict = field(default_factory=lambda: dict(DEFAULT_OUTCOME_VALUES))
    mixed_outcome: str = "won"  # all Deals closed, some won and some lost: won | lost | open

    graph_tenant_id: str = ""
    graph_client_id: str = ""
    graph_client_secret: str = ""
    mailbox: str = ""

    ai_provider: str = "openai"          # openai | azure | gemini
    openai_api_key: str = ""
    openai_model: str = ""               # exact model ID from OpenAI's models page
    azure_endpoint: str = ""             # https://<resource>.openai.azure.com
    azure_deployment: str = ""
    azure_api_version: str = ""
    azure_api_key: str = ""
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"

    # A From address on one of these domains is firm / affiliate staff (the owner
    # side). Any other From address is treated as the partner writing directly.
    internal_domains: tuple = ("firm.example", "affiliate.example")
    # Proposal tool / deal tracker mailbox(es). When one is in To/Cc of the email, the
    # Deal is expected to exist, so an Account-only Deal match no longer needs the
    # same owner. These addresses are never treated as the firm owner.
    deal_tracker_addresses: tuple = ()
    # Key used inside each Referral owners entry: [{key: {"id": user}}]. Empty = the
    # field's own API name. If Zoho rejects it, try the user-side lookup name from the
    # field's metadata (ZOHO_OWNER_LINK_FIELD=userlookup221_3).
    owner_link_field: str = ""
    max_deals_per_referral: int = 10
    deal_days_before: int = 3
    deal_days_after: int = 90
    duplicate_window_days: int = 14   # same partner + same client inside this is one referral
    allow_missing_partner: bool = True  # save an Incoming referral whose partner is not named
    lookback_minutes: int = 60
    max_body_chars: int = 20000

    @classmethod
    def from_env(cls):
        g = os.getenv
        return cls(
            zoho_client_id=g("ZOHO_CLIENT_ID", ""),
            zoho_client_secret=g("ZOHO_CLIENT_SECRET", ""),
            zoho_refresh_token=g("ZOHO_REFRESH_TOKEN", ""),
            zoho_accounts_domain=g("ZOHO_ACCOUNTS_DOMAIN", "https://accounts.zoho.in"),
            zoho_api_domain=g("ZOHO_API_DOMAIN", "https://www.zohoapis.in"),
            zoho_api_version=g("ZOHO_API_VERSION", "v8"),
            referrals_module=g("ZOHO_REFERRALS_MODULE", "CustomModule1"),
            fields=_fields_from_env(),
            referring_partners_module=g("ZOHO_REFERRING_PARTNERS_MODULE", "Referring_Partners"),
            partner_fields=_partner_fields_from_env(),
            deal_fields=_deal_fields_from_env(),
            deal_linking_module=g("ZOHO_DEAL_LINKING_MODULE", DEFAULT_DEAL_LINKING_MODULE),
            deal_child_lookup=g("ZOHO_DEAL_CHILD_LOOKUP", DEFAULT_DEAL_CHILD_LOOKUP),
            partner_linking_module=g("ZOHO_PARTNER_LINKING_MODULE", "Referring_X_Referrals"),
            partner_link_partner_lookup=g("ZOHO_PARTNER_LINK_PARTNER_LOOKUP", "Referring_Partners"),
            partner_link_referral_lookup=g("ZOHO_PARTNER_LINK_REFERRAL_LOOKUP", "Referrals"),
            deal_link_parent_lookup=g("ZOHO_DEAL_LINK_PARENT_LOOKUP", "Referrals"),
            won_stages=tuple(s.strip() for s in g("WON_DEAL_STAGES", "Closed Won").split(",") if s.strip()),
            lost_stages=tuple(s.strip() for s in g(
                "LOST_DEAL_STAGES", "Closed Lost,Closed Lost to Competition").split(",") if s.strip()),
            outcome_values={
                "open": g("OUTCOME_OPEN", DEFAULT_OUTCOME_VALUES["open"]),
                "won": g("OUTCOME_CONVERTED", DEFAULT_OUTCOME_VALUES["won"]),
                "lost": g("OUTCOME_LOST", DEFAULT_OUTCOME_VALUES["lost"]),
                "not_tracked": g("OUTCOME_NOT_TRACKED", DEFAULT_OUTCOME_VALUES["not_tracked"]),
            },
            mixed_outcome=(g("MIXED_DEAL_OUTCOME", "won").strip().lower()
                           if g("MIXED_DEAL_OUTCOME", "won").strip().lower() in ("won", "lost", "open") else "won"),
            graph_tenant_id=g("GRAPH_TENANT_ID", ""),
            graph_client_id=g("GRAPH_CLIENT_ID", ""),
            graph_client_secret=g("GRAPH_CLIENT_SECRET", ""),
            mailbox=g("REFERRAL_MAILBOX", ""),
            ai_provider=g("AI_PROVIDER", "openai").strip().lower(),
            openai_api_key=g("OPENAI_API_KEY", ""),
            openai_model=g("OPENAI_MODEL", ""),
            azure_endpoint=g("AZURE_OPENAI_ENDPOINT", "").rstrip("/"),
            azure_deployment=g("AZURE_OPENAI_DEPLOYMENT", ""),
            azure_api_version=g("AZURE_OPENAI_API_VERSION", ""),
            azure_api_key=g("AZURE_OPENAI_API_KEY", ""),
            gemini_api_key=g("GEMINI_API_KEY", ""),
            gemini_model=g("GEMINI_MODEL", "gemini-3.5-flash-lite"),
            internal_domains=tuple(
                d.strip().lower() for d in g("INTERNAL_DOMAINS", "firm.example,affiliate.example").split(",") if d.strip()
            ),
            deal_tracker_addresses=tuple(
                a.strip().lower() for a in g("DEAL_TRACKER_ADDRESSES", "").split(",") if a.strip()
            ),
            owner_link_field=g("ZOHO_OWNER_LINK_FIELD", ""),
            max_deals_per_referral=int(g("MAX_DEALS_PER_REFERRAL", "10")),
            deal_days_before=int(g("DEAL_DAYS_BEFORE", "3")),
            deal_days_after=int(g("DEAL_DAYS_AFTER", "90")),
            duplicate_window_days=int(g("DUPLICATE_WINDOW_DAYS", "14")),
            allow_missing_partner=g("ALLOW_MISSING_PARTNER", "true").strip().lower()
            not in ("false", "0", "no", "off"),
            lookback_minutes=int(g("LOOKBACK_MINUTES", "60")),
        )

    def validate(self, for_job="poll"):
        needed = ["zoho_client_id", "zoho_client_secret", "zoho_refresh_token"]
        if for_job == "poll":
            needed += ["graph_tenant_id", "graph_client_id", "graph_client_secret", "mailbox"]
        if for_job in ("poll", "ai"):
            needed += self.ai_settings_needed()
        missing = [n for n in needed if not getattr(self, n)]
        if missing:
            raise RuntimeError("Missing settings: " + ", ".join(missing))

    def ai_settings_needed(self):
        if self.ai_provider == "openai":
            return ["openai_api_key", "openai_model"]
        if self.ai_provider == "azure":
            return ["azure_endpoint", "azure_deployment", "azure_api_version", "azure_api_key"]
        if self.ai_provider == "gemini":
            return ["gemini_api_key", "gemini_model"]
        raise RuntimeError(f"Unknown AI_PROVIDER: {self.ai_provider!r} (use openai, azure or gemini)")