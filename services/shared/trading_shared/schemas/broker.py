from pydantic import BaseModel, Field, field_validator, model_validator

from trading_shared.broker.catalog import DEFAULT_BROKER, normalize_broker_id


class BrokerCredentialRequest(BaseModel):
    """Create or partially update broker credentials.

    Field meanings depend on ``broker``:
    - angel_one: api_key, client_code, password, totp_secret
    - kotak_neo: api_key=consumer token, client_code=UCC, password=MPIN,
      totp_secret, mobile_number
    """

    broker: str | None = Field(default=None, description="angel_one | kotak_neo")
    api_key: str | None = Field(default=None, min_length=8)
    client_code: str | None = Field(default=None, min_length=1, max_length=32)
    password: str | None = Field(default=None, min_length=1)
    totp_secret: str | None = Field(
        default=None,
        min_length=16,
        description="Base32 TOTP secret from authenticator QR",
    )
    mobile_number: str | None = Field(
        default=None,
        min_length=10,
        max_length=16,
        description="Kotak Neo registered mobile (+91…)",
    )

    @field_validator(
        "api_key", "client_code", "password", "totp_secret", "mobile_number", "broker", mode="before"
    )
    @classmethod
    def blank_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("broker")
    @classmethod
    def normalize_broker(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return normalize_broker_id(value)

    @model_validator(mode="after")
    def require_at_least_one_field(self) -> "BrokerCredentialRequest":
        if not any(
            [
                self.api_key,
                self.client_code,
                self.password,
                self.totp_secret,
                self.mobile_number,
            ]
        ):
            raise ValueError("Provide at least one credential field to save or update")
        return self


class BrokerSelectRequest(BaseModel):
    broker: str = Field(..., description="angel_one | kotak_neo")

    @field_validator("broker")
    @classmethod
    def normalize_broker(cls, value: str) -> str:
        return normalize_broker_id(value)


class BrokerConnectionResponse(BaseModel):
    connected: bool = False
    credentials_configured: bool = False
    session_valid: bool = False
    needs_reconnect: bool = False
    client_code: str | None = None
    feed_token_available: bool = False
    expires_at: str | None = None
    cached_in_redis: bool = False
    error: str | None = None
    broker: str | None = DEFAULT_BROKER
    active_broker: str | None = None
    available_brokers: list[dict] | None = None
    broker_statuses: dict | None = None


class BrokerProfileResponse(BaseModel):
    status: bool
    data: dict | None = None
    message: str | None = None


class BrokerFundsResponse(BaseModel):
    status: bool
    data: dict | None = None
    message: str | None = None


class BrokerHoldingsResponse(BaseModel):
    status: bool
    data: list | dict | None = None


class BrokerPositionsResponse(BaseModel):
    status: bool
    data: list | dict | None = None


class BrokerAccountSnapshotResponse(BaseModel):
    connected: bool = False
    message: str | None = None
    orders: list[dict] = []
    positions: list[dict] = []
    holdings: list[dict] = []
    trades: list[dict] = []
    fetched_at: str | None = None


class BrokerReportsResponse(BaseModel):
    """Angel One Reports & Statements — SmartAPI-backed where available."""

    connected: bool = False
    message: str | None = None
    fetched_at: str | None = None
    catalog: list[dict] = []
    angel_app_url: str | None = None
    order_history: dict = {}
    trades_and_charges: dict = {}
    profit_and_loss: dict = {}
    fund_transactions: dict = {}
    downloads: dict = {}
