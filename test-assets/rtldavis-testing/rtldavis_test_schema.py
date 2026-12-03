"""Extended WeeWX archive schema for RTL-Davis receiver testing."""

# Third-Party Libraries
from weewx.schemas.wview_extended import schema as base

WIND_VALIDATION_FIELDS = (
    "windGust10",
    "windGust10Raw",
    "windGust5Rx",
    "windGust10Rx",
    "windGust10RxAtIss",
    "windGust10Age",
    "windGust10Timestamp",
    "windGust5RxSamples",
    "windGust10RxSamples",
    "windGust10RxSpan",
    "windGust10RxSamplesAtIss",
    "windGust10RxSpanAtIss",
)

schema = {
    "table": list(base["table"]),
    "day_summaries": list(base["day_summaries"]),
}

for name in WIND_VALIDATION_FIELDS:
    if not any(column == name for column, _ in schema["table"]):
        schema["table"].append((name, "REAL"))

    if not any(column == name for column, _ in schema["day_summaries"]):
        schema["day_summaries"].append((name, "scalar"))
