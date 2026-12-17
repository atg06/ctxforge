"""Token budget accounting for language model prompts."""


class TokenBudget:
    """Tracks how many tokens remain in a prompt budget."""

    def __init__(self, limit):
        self.limit = limit
        self.used = 0

    def remaining(self):
        return self.limit - self.used

    def spend(self, tokens):
        """Consume tokens from the budget."""
        if tokens > self.remaining():
            raise ValueError("token budget exceeded")
        self.used += tokens


def count_tokens(text):
    """Estimate the token count of text."""
    return len(text) // 4 + 1
