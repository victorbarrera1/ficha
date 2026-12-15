"""ficha inside a FastAPI app: charge per request and receive payment webhooks.

    pip install git+https://github.com/victorbarrera1/ficha fastapi uvicorn
    ficha init                     # writes the ficha.toml this app reads
    uvicorn examples.fastapi_app:app
"""

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse

from ficha import Ficha, InvalidSignature, NotEnoughCredits, RateLimited

billing = Ficha("app.db", "ficha.toml")
app = FastAPI()


@app.post("/chat")
def chat(user_id: str, prompt: str):
    estimate = billing.estimate("my-model", prompt, max_output_tokens=1000)
    try:
        with billing.hold(user_id, estimate, feature="chat") as hold:
            # response = client.chat.completions.create(...)  # your real call
            input_tokens, output_tokens = 900, 300  # response.usage...
            hold.settle(
                billing.price("my-model", input_tokens=input_tokens, output_tokens=output_tokens)
            )
    except NotEnoughCredits as exc:
        raise HTTPException(402, "Out of credits") from exc
    except RateLimited as exc:
        raise HTTPException(429, f"Try again in {exc.retry_after:.0f}s") from exc
    return {"answer": "...", "credits_left": billing.balance(user_id)}


@app.post("/buy/{pack}")
def buy(pack: str, user_id: str, email: str | None = None):
    checkout = billing.checkout(user_id, pack, email=email)
    return RedirectResponse(checkout.url, status_code=303)


@app.post("/webhooks/{provider}")
async def webhook(provider: str, request: Request):
    try:
        result = billing.handle_webhook(
            provider,
            headers=dict(request.headers),
            body=await request.body(),
            query=dict(request.query_params),
        )
    except InvalidSignature as exc:
        raise HTTPException(400, "bad signature") from exc
    return {"outcome": result.outcome}
