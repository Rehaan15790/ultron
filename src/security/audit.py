import json
import logging
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler

from src.config import settings


class AuditLogger:
    def __init__(self):
        self.logger = logging.getLogger("ultron.audit")
        self.logger.setLevel(logging.INFO)
        
        # Prevent adding multiple handlers if imported multiple times
        if not self.logger.handlers:
            # Rotating file handler (JSON Lines). Every routing decision is
            # logged, so an unbounded file fills the disk over time.
            handler = RotatingFileHandler(
                settings.AUDIT_LOG_PATH,
                maxBytes=settings.AUDIT_MAX_BYTES,
                backupCount=settings.AUDIT_BACKUP_COUNT,
                encoding="utf-8",
            )
            handler.setFormatter(logging.Formatter('%(message)s'))
            self.logger.addHandler(handler)
            
            # Console Handler (Optional, for dev)
            console = logging.StreamHandler()
            console.setLevel(logging.WARNING) 
            self.logger.addHandler(console)

    def log_event(self, event_type: str, details: dict):
        """
        Logs a security event.
        event_type: router.decision | tool.allowed | tool.denied | tool.error | llm.error | model.anomaly
        """
        record = {
            "timestamp": datetime.now(UTC).isoformat(),
            "event": event_type,
            "details": details
        }
        self.logger.info(_redact(json.dumps(record, default=str)))


def _redact(line: str) -> str:
    # Error details are str(exception) from SDKs, which can echo a request URL
    # or header. Scrub every configured secret, whatever the event.
    for secret in (settings.ANTHROPIC_API_KEY, settings.OPENAI_API_KEY, settings.ELEVENLABS_API_KEY):
        if secret and len(secret) >= 8:
            line = line.replace(secret, "[REDACTED]")
    return line

# Singleton instance
audit = AuditLogger()