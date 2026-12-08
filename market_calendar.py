"""Trusted exchange sessions for the supported MIC set; unknown MICs fail closed."""
from datetime import date, datetime, timezone

MIC_CALENDARS = {
    "XNAS": "XNAS", "XNYS": "XNYS", "XETR": "XETR", "XPAR": "XPAR",
    "XAMS": "XAMS", "XMIL": "XMIL", "XLON": "XLON",
}


def expected_sessions(mic, start, end, *, as_of):
    if mic not in MIC_CALENDARS:
        raise ValueError("UNSUPPORTED_MKD_MIC_CALENDAR")
    if type(start) is not date or type(end) is not date or start > end:
        raise ValueError("INVALID_CALENDAR_WINDOW")
    if not isinstance(as_of, datetime) or as_of.utcoffset() is None:
        raise ValueError("CALENDAR_CUTOFF_MUST_BE_AWARE")
    try:
        import exchange_calendars as xcals
        calendar = xcals.get_calendar(MIC_CALENDARS[mic])
    except (ImportError, ValueError, RuntimeError) as exc:
        raise ValueError("TRUSTED_EXCHANGE_CALENDAR_UNAVAILABLE") from exc
    cutoff = as_of.astimezone(timezone.utc)
    result = []
    sessions = calendar.sessions_in_range(start.isoformat(), end.isoformat())
    for session in sessions:
        close = calendar.session_close(session).to_pydatetime().astimezone(timezone.utc)
        if close <= cutoff:
            result.append(session.date())
    return result
