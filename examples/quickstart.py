"""Charge a user for each AI answer. Runs offline: the model is simulated.

    python examples/quickstart.py
"""

from ficha import Ficha, NotEnoughCredits, RateLimited

billing = Ficha(
    "quickstart.db",
    {
        "pricing": {"credits_per_usd": 1000, "markup": 3},
        # What your model provider charges you, in USD per million tokens.
        "models": {"my-model": {"input": 2.50, "output": 10.00}},
        "plans": {"free": {"free_credits_monthly": 500, "limits": {"chat": {"per_minute": 5}}}},
    },
)


def call_model(prompt: str) -> tuple[str, int, int]:
    """Replace with your real LLM call. Return the text and the token counts."""
    return f"You asked: {prompt}", 900, 300


def answer(user: str, prompt: str) -> str:
    estimate = billing.estimate("my-model", prompt, max_output_tokens=1000)
    try:
        with billing.hold(user, estimate, feature="chat") as hold:
            text, input_tokens, output_tokens = call_model(prompt)
            hold.settle(
                billing.price("my-model", input_tokens=input_tokens, output_tokens=output_tokens)
            )
    except NotEnoughCredits:
        return "You are out of credits. Buy a pack to keep going."
    except RateLimited as exc:
        return f"Slow down: try again in {exc.retry_after:.0f} seconds."
    return text


if __name__ == "__main__":
    print(answer("ana", "Write a haiku about invoices"))
    print("ana has", billing.balance("ana"), "credits left")
    billing.close()
