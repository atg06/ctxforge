"""Fit snippets into a token budget."""
from mylib.budget.budget import TokenBudget, count_tokens


def pack_snippets(snippets, limit):
    """Greedily pack snippets while the token budget allows."""
    budget = TokenBudget(limit)
    chosen = []
    for s in snippets:
        cost = count_tokens(s)
        if cost <= budget.remaining():
            budget.spend(cost)
            chosen.append(s)
    return chosen
