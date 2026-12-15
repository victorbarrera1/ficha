"""ficha inside a Flask app.

    pip install git+https://github.com/victorbarrera1/ficha flask
    ficha init                     # writes the ficha.toml this app reads
    flask --app examples/flask_app.py run
"""

from flask import Flask, abort, redirect, request

from ficha import Ficha, InvalidSignature, NotEnoughCredits

billing = Ficha("app.db", "ficha.toml")
app = Flask(__name__)


@app.post("/summarize")
def summarize():
    user = request.form["user_id"]
    try:
        billing.charge(user, 20, feature="summary")  # a flat price per summary
    except NotEnoughCredits:
        return {"error": "out of credits"}, 402  # Flask's abort() has no 402
    return {"summary": "...", "credits_left": billing.balance(user)}


@app.post("/buy/<pack>")
def buy(pack):
    checkout = billing.checkout(request.form["user_id"], pack, email=request.form.get("email"))
    return redirect(checkout.url, code=303)


@app.post("/webhooks/<provider>")
def webhook(provider):
    try:
        result = billing.handle_webhook(
            provider,
            headers=dict(request.headers),
            body=request.get_data(),
            query=request.args.to_dict(),
        )
    except InvalidSignature:
        abort(400)
    return {"outcome": result.outcome}
