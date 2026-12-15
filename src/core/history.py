import threading
from typing import Any


class HistoryManager:
    def __init__(self, system_message: str):
        if not system_message:
            raise ValueError("System message cannot be empty")
        self.system_message = system_message
        self.conversation: list[dict[str, str]] = []
        self.max_turns = 20 # P1 simple truncation limit
        # Held for a whole turn (user message -> model call -> reply or
        # rollback) so concurrent requests on one session cannot interleave.
        self.turn_lock = threading.Lock()
        self.waiting = 0   # turns queued for turn_lock; guarded in src.main

    def add_user_message(self, text: str):
        self.conversation.append({"role": "user", "content": text})

    def add_assistant_message(self, text: str):
        self.conversation.append({"role": "assistant", "content": text})

    def pop_last(self):
        """Drop the most recent entry - used to roll back a failed turn."""
        if self.conversation:
            self.conversation.pop()

    def get_messages(self, system_context: str = "") -> list[dict[str, Any]]:
        """
        Build the message list. `system_context` (e.g. user profile memory) is
        appended to the SYSTEM message at call time rather than stored in the
        conversation, so it never accumulates and is never attributed to the user.
        """
        system_content = self.system_message
        if system_context:
            system_content = f"{self.system_message}\n\n{system_context}"

        messages = [{"role": "system", "content": system_content}]

        # Truncate if conversation gets too long (keep the most recent turns)
        if len(self.conversation) > self.max_turns * 2:
            self.conversation = self.conversation[-(self.max_turns * 2):]
            # A rolled-back turn can leave an odd count, so the cut may land
            # mid-turn; never open the window on an orphaned assistant reply.
            while self.conversation and self.conversation[0]["role"] != "user":
                self.conversation.pop(0)

        messages.extend(self.conversation)
        return messages

    def clear(self):
        self.conversation.clear()
