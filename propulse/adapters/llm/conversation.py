"""The conversation shape a provider accepts, checked before any request is sent."""

from collections.abc import Sequence

from propulse.domain.llm import ChatMessage


class InvalidConversation(ValueError):  # noqa: N818 - a caller bug, not a model failure
    """The messages cannot be sent as given: a caller bug, raised before any request."""


def check_conversation(messages: Sequence[ChatMessage]) -> None:
    """Require ``system`` turns only at the start, then at least one turn, ending with ``user``.

    Args:
        messages: The conversation.

    Raises:
        InvalidConversation: A ``system`` turn follows another turn, or the conversation does
            not end with a ``user`` turn.
    """
    seen_other = False
    for message in messages:
        if message.role == "system":
            if seen_other:
                raise InvalidConversation("system turns must all come before the other turns")
        else:
            seen_other = True
    if not messages or messages[-1].role != "user":
        raise InvalidConversation("the conversation must end with a user turn")
