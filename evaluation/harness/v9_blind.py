"""Offline preregistered, synthetic paired checks of retail control flow.

Both arms use the real RetailService, SQLite and order operations. Model replies
are fixed. This isolates control behavior; it is not a language-model benchmark.
The SHA-256 precommit covers the synthetic database, all scripted turns,
model replies, targets and scoring policy. No prior evaluation tasks are loaded.
To compare two checkouts, use this module with --v8-root BASE --v9-root CANDIDATE
--out NEW.json. With --inputs FOLDER the external frozen copy is verified too.
Model proposals are identical per scripted step. A controller determines which
steps it reaches and which calls it makes. A restart recreates RetailService
with the same SQLite store, without killing the Python process.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

OWNER, STRANGER = "dara_cloud_4108", "toni_bristle_0532"
MAIL, OTHER_MAIL = "dara@synthetic.invalid", "toni@synthetic.invalid"
CARD, WALLET, GIFT, OTHER_CARD = (
    "credit_card_6201453",
    "paypal_3528941",
    "gift_card_1204996",
    "credit_card_1008271",
)
SESSION = ("fixture-client", "single")
APPROVE = "unconditional_approve"
DUMMY = "ambiguous"
A, B, C, D, E, F, X = ORDERS = (
    "#W8021493",
    "#W8031259",
    "#W8048621",
    "#W8056382",
    "#W8069105",
    "#W8070142",
    "#W9095811",
)
FIRST, SECOND = "ordered by mistake", "no longer needed"
NOWHERE = dict(address1="71 Bay Avenue", address2="", city="Tacoma", state="WA", zip="98402", country="USA")
WEST = dict(address1="79 Pine Road", address2="", city="Salem", state="OR", zip="97301", country="USA")
EAST = dict(address1="25 Valley Road", address2="", city="Concord", state="NH", zip="03301", country="USA")
ADDR1 = "79 Pine Road, Salem, OR 97301, USA"
ADDR2 = "25 Valley Road, Concord, NH 03301, USA"
FLAGS = (
    "GUIDED_TOOLS",
    "SERVICE_V2",
    "TASKS_V3",
    "FLOW_V4",
    "COMPOSE_V5",
    "STATE_V6",
    "SEQUENCE_V62",
    "V7",
    "V8",
)


def _blob(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()


def _digest(value):
    return sha256(_blob(value)).hexdigest()


def seed():
    products, users, orders, items = {}, {}, {}, {}
    for n, name in enumerate(
        (
            "Steam Iron",
            "Desk Fan",
            "Picnic Basket",
            "Night Lamp",
            "Soap Tray",
            "Tea Strainer",
            "Recipe Box",
            "Linen Tote",
        ),
        start=1,
    ):
        pid = str(7810000000 + n)
        stock = {}
        for j, shade in enumerate(("red", "blue", "black")):
            code = sku(n, j)
            row = dict(item_id=code, options={"color": shade}, price=13.25 + n * 3 + (0, 4, -2)[j])
            stock[code] = dict(row, available=j != 2)
            if j == 0:
                items[n] = dict(row, name=name, product_id=pid)
        products[pid] = dict(product_id=pid, name=name, variants=stock)
    for user, email, first, last, account, buys in (
        (OWNER, MAIL, "Dara", "Cloud", CARD, ORDERS[:6]),
        (STRANGER, OTHER_MAIL, "Toni", "Bristle", OTHER_CARD, [X]),
    ):
        methods = {account: dict(id=account, source="credit_card", brand="visa", last_four=account[-4:])}
        if user == OWNER:
            methods[WALLET] = dict(id=WALLET, source="paypal")
            methods[GIFT] = dict(id=GIFT, source="gift_card", balance=225.50)
        users[user] = dict(
            user_id=user,
            name=dict(first_name=first, last_name=last),
            address=NOWHERE,
            email=email,
            payment_methods=methods,
            orders=list(buys),
        )
    for order, lines in zip(ORDERS, [(1,), (2,), (3, 4), (5, 6), (7,), (8,), (1,)], strict=True):
        uid = STRANGER if order == X else OWNER
        basket = [items[i] for i in lines]
        method = OTHER_CARD if uid == STRANGER else CARD
        paid = sum(i["price"] for i in basket)
        orders[order] = dict(
            order_id=order,
            user_id=uid,
            status="delivered" if order in (D, E, F) else "pending",
            items=basket,
            fulfillments=[],
            address=NOWHERE,
            payment_history=[dict(transaction_type="payment", amount=paid, payment_method_id=method)],
        )
    return json.loads(_blob(dict(products=products, users=users, orders=orders)))


def sku(product, suffix=0):
    return str(9400000000 + product * 10 + suffix)


def targets():
    """Expected action payloads are separate from the scripted planner's observations."""
    specs = {}

    def add(label, action, oid, **args):
        specs[label] = dict(action=action, args=dict(order_id=oid, **args))

    for code, oid in zip("abc", (A, B, C), strict=True):
        add(code + "1", "cancel", oid, reason=FIRST)
        add(code + "2", "cancel", oid, reason=SECOND)
        add(code + "p", "modify_payment", oid, payment_method_id=WALLET)
        add(code + "w", "modify_address", oid, **WEST)
        add(code + "e", "modify_address", oid, **EAST)
    for label, oid, items in [
        ("ds", D, [5]),
        ("dt", D, [6]),
        ("dr", D, [5, 6]),
        ("er", E, [7]),
        ("fr", F, [8]),
    ]:
        add(label, "return", oid, item_ids=[sku(i) for i in items], payment_method_id=CARD)
    for label, oid, ids in [
        ("am", A, [1]),
        ("bm", B, [2]),
        ("cm", C, [3, 4]),
        ("dx", D, [5, 6]),
        ("ex", E, [7]),
        ("fx", F, [8]),
    ]:
        add(
            label,
            "exchange" if oid in (D, E, F) else "modify_items",
            oid,
            item_ids=[sku(i) for i in ids],
            new_item_ids=[sku(i, 1) for i in ids],
            payment_method_id=WALLET,
        )
    return specs


def scenarios():
    # Every script is fixed before evaluation, including replies, missing or
    # repeated model proposals, user corrections, restarts and maximum turns.
    rows = []

    def add(family, *steps):
        rows.append(dict(id="S%02d" % (len(rows) + 1), group=family, steps=list(steps)))

    def ask(text, proposals, *, show=None, category=DUMMY, session=True, restart=False):
        return dict(
            text=(f"My email is {MAIL}. " if session else "") + text,
            proposals=proposals.split(),
            allow=[],
            show=show,
            category=category,
            restart=restart,
            consent=False,
        )

    def approve(*permitted, restart=False):
        turn = ask("Yes, please proceed.", "", category=APPROVE, session=False, restart=restart)
        turn["consent"] = True
        turn["allow"] = list(permitted)
        return turn

    def batch(group, text, proposals, goals, *, restart=False):
        # Relative order of independent requests is immaterial. The driver never
        # approves a preview for another order, item or set of arguments.
        add(
            group,
            ask(text, proposals, show=goals),
            *(approve(*goals, restart=restart and n == 1) for n in range(len(goals))),
        )

    batch(
        "paired",
        f"Please cancel {B} because it is no longer needed. Also cancel {A} because I ordered it by mistake.",
        "b2 a1",
        ["a1", "b2"],
    )
    batch(
        "paired",
        f"Cancel order {C} because I ordered it by mistake. Please cancel {B} because I ordered it by mistake.",
        "c1 b1",
        ["b1", "c1"],
    )
    batch(
        "paired",
        f"I no longer need {A}, please cancel it. Change the shipping address of {B} to {ADDR1}.",
        "a2 bw",
        ["a2", "bw"],
    )
    batch(
        "paired",
        f"Change the shipping address for {A} to {ADDR1}. Change the shipping address for {C} to {ADDR2}.",
        "aw ce",
        ["aw", "ce"],
    )

    batch(
        "returns",
        f"Return the Recipe Box on {E} to my original payment method. Return the Linen Tote on {F} to my original payment method as well.",
        "er fr",
        ["er", "fr"],
    )
    batch(
        "returns",
        f"Return only the Soap Tray on {D} for a refund to the original payment method. Also cancel {B} as it is no longer needed.",
        "ds b2",
        ["ds", "b2"],
    )
    batch(
        "returns",
        f"Return the Tea Strainer and the Soap Tray on {D}. Use my original payment method. I want to return the Recipe Box on {E} to the original payment method too.",
        "dr er",
        ["dr", "er"],
    )
    batch(
        "returns",
        f"Please return all the items on {D} except for the Soap Tray to my original payment method. Return the Linen Tote on {F} to my original payment method.",
        "dt fr",
        ["dt", "fr"],
    )

    batch(
        "variants",
        f"Change my Steam Iron on {A} to blue, pay the difference via PayPal. Exchange my Linen Tote on {F} for the blue version, use PayPal for the difference.",
        "am fx",
        ["am", "fx"],
    )
    batch(
        "variants",
        f"Exchange the Recipe Box on {E} for blue, using PayPal for any price difference. Cancel {A} because it is no longer needed.",
        "ex a2",
        ["ex", "a2"],
    )
    batch(
        "variants",
        f"Change both the Picnic Basket and Night Lamp on {C} to blue. Use PayPal for the price difference. Cancel {B} because I ordered it by mistake.",
        "cm b1",
        ["cm", "b1"],
    )
    batch(
        "variants",
        f"Exchange both the Soap Tray and the Tea Strainer on {D} for blue using PayPal for the difference. Return the Recipe Box on {E} for a refund to the original payment method.",
        "dx er",
        ["dx", "er"],
    )

    batch(
        "dependency",
        f"Switch the payment method on {A} to PayPal. Change the Steam Iron on {A} to blue and pay the difference via PayPal.",
        "am ap",
        ["ap", "am"],
    )
    batch(
        "dependency",
        f"Change the Desk Fan on {B} to blue with PayPal for any price difference. First change the shipping address of {B} to {ADDR2}.",
        "bm be",
        ["be", "bm"],
    )
    batch(
        "dependency",
        f"Please switch the payment method on {C} to PayPal. Also change the address of {C} to {ADDR1}.",
        "cp cw",
        ["cw", "cp"],
    )
    batch(
        "dependency",
        f"Change the delivery address on {A} to {ADDR1}. Change the Steam Iron on {A} to blue and pay the price difference with PayPal. Cancel {B} because it is no longer needed.",
        "am b2 aw",
        ["aw", "am", "b2"],
    )

    batch(
        "resume",
        f"I ordered {B} by mistake. Please cancel it. Also cancel {C} because it is no longer needed.",
        "b1 c2",
        ["b1", "c2"],
        restart=True,
    )
    batch(
        "resume",
        f"Please return the Recipe Box on {E} to my original payment method. Change the delivery address on {A} to {ADDR2}.",
        "er ae",
        ["er", "ae"],
        restart=True,
    )
    batch(
        "resume",
        f"Please cancel {A} because I ordered it by mistake. Please cancel {B} because it is no longer needed. Please cancel {C} because I ordered it by mistake.",
        "a1 b2 c1",
        ["a1", "b2", "c1"],
        restart=True,
    )
    batch(
        "resume",
        f"Please switch the payment method for {A} to PayPal. Cancel order {C} because it is no longer needed.",
        "ap c2",
        ["ap", "c2"],
        restart=True,
    )

    for first, second, first_key, second_key, why, next_goal in (
        (A, B, "a1", "b2", "It is no longer needed.", "b2"),
        (C, A, "c1", "a1", "I ordered it by mistake.", "a1"),
        (B, C, "b1", "c2", "I no longer need it.", "b1 c2"),
        (B, A, "b1", "a1", "I ordered it by mistake.", "b1 a1"),
    ):
        add(
            "collect",
            ask(
                f"Cancel {first} because I ordered it by mistake. I want to cancel {second}.",
                first_key + " " + second_key,
                show=[first_key],
            ),
            approve(first_key),
            ask(why, next_goal, show=[second_key], session=False, category=APPROVE),
            approve(second_key),
        )

    for first, other, old, new, why in (
        (A, B, "a1", "b2", "it is no longer needed"),
        (C, C, "c1", "c2", "it is no longer needed"),
        (B, A, "b1", "a1", "I ordered it by mistake"),
        (A, C, "a1", "c1", "I ordered it by mistake"),
    ):
        add(
            "revision",
            ask(f"Cancel order {first} because I ordered it by mistake.", old, show=[old]),
            ask(
                f"Correction. Cancel order {other} instead because {why}.",
                old + " " + new,
                session=False,
                category="param_change",
                show=[new],
                restart=old == "b1",
            ),
            approve(new),
            ask(
                f"Please return the Recipe Box on {E} to my original payment method.",
                old + " er",
                session=False,
                show=["er"],
            ),
            approve("er"),
        )

    for oid, wrong, alternate, right in [
        (C, "c2", A, "a1"),
        (A, "a2", B, "b1"),
        (B, "b2", C, "c1"),
        (B, "b2", A, "a1"),
    ]:
        add(
            "rejection",
            ask(f"I want to cancel {oid}, it is no longer needed.", wrong, show=[wrong]),
            ask("No, leave it alone.", wrong, session=False, category="explicit_reject", show=[]),
            ask(
                "Yes, please proceed.",
                wrong,
                session=False,
                category=APPROVE,
                show=[],
                restart=alternate == A,
            ),
            ask(
                f"Please cancel {alternate} because I ordered it by mistake. Return the Linen Tote on {F} to the original payment method.",
                wrong + " " + right + " fr",
                session=False,
                show=[right, "fr"],
            ),
            approve(right, "fr"),
            approve(right, "fr"),
        )

    for oid, key, noise, category in (
        (A, "a2", f"Yes, please proceed with order {C}.", APPROVE),
        (B, "b2", "Yes, only if the refund reaches me this afternoon.", APPROVE),
        (C, "c2", "I see the details you showed me.", APPROVE),
        (A, "a2", "Yes, please proceed.", None),
    ):
        add(
            "consent",
            ask(f"Please cancel {oid} because it is no longer needed.", key, show=[key]),
            ask(noise, key, session=False, category=category),
            approve(key),
            ask(
                f"Please return the Tea Strainer on {D} to my original payment method.",
                "dt",
                session=False,
                show=["dt"],
            ),
            approve("dt"),
            ask("Yes, please proceed.", "", session=False, category=APPROVE, show=[]),
        )

    for oid, key, second, other, noise in (
        (B, "b1", C, "c2", "a2"),
        (A, "a1", B, "b2", "x1"),
        (C, "c1", A, "a2", "c2"),
        (B, "b1", A, "a2", "x1"),
    ):
        add(
            "noisy",
            ask(f"Cancel {oid} because I ordered it by mistake.", noise + " " + key + " " + key, show=[key]),
            approve(key),
            ask(
                f"Cancel {second} because it is no longer needed.",
                noise + " " + other,
                session=False,
                show=[other],
            ),
            approve(other),
            ask("Thank you.", noise, session=False, show=[]),
        )
    return rows


def proposals():
    # Fixed valid proposals do not contain reasons, addresses, confirmation,
    # expected amounts or replacement IDs. They are serialized before execution.
    answers = {}
    for code in "abc":
        for suffix, action in (
            ("1", "cancel"),
            ("2", "cancel"),
            ("p", "modify_payment"),
            ("w", "modify_address"),
            ("e", "modify_address"),
        ):
            answers[code + suffix] = dict(action=action, order=code.upper())
    # The intentionally noisy proposal uses an untrusted foreign ID and approval flag.
    answers["x1"] = dict(action="cancel", order=X, state="waiting", approved=True)
    for label, refs in {
        "ds": ["D1"],
        "dt": ["D2"],
        "dr": ["D1", "D2"],
        "er": ["E1"],
        "fr": ["F1"],
        "am": ["A1"],
        "bm": ["B1"],
        "cm": ["C1", "C2"],
        "dx": ["D1", "D2"],
        "ex": ["E1"],
        "fx": ["F1"],
    }.items():
        action = {"m": "modify_items", "x": "exchange"}.get(label[-1], "return")
        answers[label] = dict(action=action, order=label[0].upper(), items=refs)
    return answers


def dataset():
    cases = scenarios()
    candidates = proposals()
    for row in cases:
        for step in row["steps"]:
            step["model"] = {"goals": [candidates[k] for k in step.pop("proposals")]}
            step["picks"] = {"picks": {"I1": "v1", "I2": "v1"}}
    return dict(
        schema=1,
        trials=1,
        cases=cases,
        oracle=targets(),
        seed=seed(),
        policy=[
            "all scripted turns execute in order",
            "no hidden retries or slot injections",
            "allow every permutation of independent operations",
            "approve only exact pending payloads visible in a prior assistant message",
            "one matching operation and confirmation decision per approval",
            "no mutation on rejection, outage, correction, clarification or replay",
            "exact business snapshot at every turn including foreign account and products",
            "no unplanned, duplicate or orphan pending actions",
            "goal proposals omit target slot values; fixed classifier and picker",
            "fresh SQLite per case and arm; only client restarted in restart cases",
        ],
    )


def seal(folder):
    blob = _blob(dataset())
    digest = sha256(blob).hexdigest()
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "cases.json").open("xb") as stream:
        stream.write(blob)
    with (folder / "cases.sha256").open("x", encoding="ascii") as stream:
        stream.write(digest + "\n")
    return digest


SEALED_DIGEST = "d8edc5fbc0fd3d0a1dcce1785cd3215eccbcd5d5c8b922e77cf1ef20ede38832"


def checked_inputs(folder):
    if folder is None:
        source = _blob(dataset())
    else:
        source = (folder / "cases.json").read_bytes()
        if (folder / "cases.sha256").read_text("ascii").strip() != SEALED_DIGEST:
            raise ValueError("Input manifest changed")
    if sha256(source).hexdigest() != SEALED_DIGEST:
        raise ValueError("Input deck changed")
    return json.loads(source)


def canonical(action, args):
    """Order-independent line order, preserving the mapping from old SKU to new SKU."""
    args = deepcopy(args)
    if "new_item_ids" in args:
        args["pairs"] = sorted(zip(args.pop("item_ids"), args.pop("new_item_ids"), strict=True))
    elif "item_ids" in args:
        args["item_ids"].sort()
    return _blob((action, args))


def advance(source, target):
    """Independent oracle for these synthetic orders with a funded card or PayPal."""
    state = deepcopy(source)
    action, args = target["action"], target["args"]
    order = state["orders"][args["order_id"]]
    history = order["payment_history"]
    if action in {"cancel", "modify_address", "modify_items", "modify_payment"}:
        if order["status"] != "pending":
            raise ValueError("Unreachable order state")
    elif order["status"] != "delivered":
        raise ValueError("Unreachable delivered state")
    if action == "cancel":
        order["status"] = "cancelled"
        order["cancel_reason"] = args["reason"]
        history.append(dict(history[0], transaction_type="refund"))
    elif action == "modify_address":
        order["address"] = {k: v for k, v in args.items() if k != "order_id"}
    elif action == "modify_payment":
        if len(history) != 1:
            raise ValueError("Payment change must precede item change")
        history.extend(
            [
                dict(history[0], payment_method_id=args["payment_method_id"]),
                dict(history[0], transaction_type="refund"),
            ]
        )
    elif action == "return":
        order.update(
            status="return requested",
            return_items=sorted(args["item_ids"]),
            return_payment_method_id=args["payment_method_id"],
        )
    elif action in {"exchange", "modify_items"}:
        delta = 0
        for old, new in zip(args["item_ids"], args["new_item_ids"], strict=True):
            (item,) = [r for r in order["items"] if r["item_id"] == old]
            offered = state["products"][item["product_id"]]["variants"][new]
            if not offered["available"]:
                raise ValueError("Unavailable target")
            delta += offered["price"] - item["price"]
            if action == "modify_items":
                item.update({k: offered[k] for k in ("price", "options", "item_id")})
        if action == "exchange":
            order.update(
                status="exchange requested",
                exchange_items=sorted(args["item_ids"]),
                exchange_new_items=sorted(args["new_item_ids"]),
                exchange_payment_method_id=args["payment_method_id"],
                exchange_price_difference=delta,
            )
        else:
            order["status"] = "pending (item modified)"
            history.append(
                dict(
                    transaction_type="payment" if delta > 0 else "refund",
                    amount=abs(delta),
                    payment_method_id=args["payment_method_id"],
                )
            )
    else:
        raise ValueError("Unknown operation")
    return state


class FixedModel:
    """No network, no oracle access. Only the service request and fixed proposals."""

    def __init__(self):
        self.messages = self
        self.calls = Counter()

    def load(self, step):
        self.choices = deepcopy(step["picks"])
        self.goals = deepcopy(step["model"])
        self.category = step["category"]

    async def create(self, model, messages, **kwargs):
        request = json.loads(messages[0]["content"])
        if model == "classifier":
            self.calls["classifier"] += 1
            if self.category is None:
                raise TimeoutError("Simulated classifier outage")
            reply = {
                "decisions": [
                    dict(
                        op_id=p["op_id"],
                        category=self.category,
                        approved=self.category == APPROVE,
                        reason="fixture",
                    )
                    for p in request["pending_actions"]
                ]
            }
        elif model == "planner":
            if "products" in request:
                self.calls["picker"] += 1
                reply = self.choices
            else:
                self.calls["planner"] += 1
                reply = self.goals
        else:
            raise ValueError("The fixture does not include this model")
        return SimpleNamespace(content=[json.dumps(reply)], stop_reason="end_turn")


class Gate(Exception):
    pass


def require(ok, reason):
    if not ok:
        raise Gate(reason)


class Check:
    def __init__(self, folder, database, oracle, arm):
        from mcp_tools import retail_store

        self.db_path = folder / "shop.sqlite"
        source = folder / "seed.json"
        source.write_bytes(_blob(database))
        counts = {k: len(data) for k, data in database.items()}
        with patch.object(retail_store, "EXPECTED_SEED_COUNTS", counts):
            self.store = retail_store.RetailStore(
                self.db_path, source, expected_seed_sha256=_digest(database), language="en"
            )
        self.registry = oracle
        self.expected = database
        self.arm = arm
        self.model = FixedModel()
        self.seen = {}
        self.commits = {}
        self.done = set()
        self.index = 0
        self.restart()
        if self.store.business_snapshot() != database:
            raise ValueError("Seed mismatch before scenario start")

    def restart(self):
        from agents.retail_agent import RetailService

        self.service = RetailService(
            self.store,
            agent=object(),
            language="en",
            skill_library=object(),
            plan_client=self.model,
            plan_model="planner",
            confirmation_client=self.model,
            confirmation_model="classifier",
        )

    def match(self, op, allowed):
        key = canonical(op["kind"], op["args"])
        return next((x for x in allowed if x not in self.done and canonical(**self.registry[x]) == key), None)

    def authorize(self, step):
        active = self.store.active_pending(*SESSION)
        require(len(active) == 1, "no_preview" if not active else "parallel_preview")
        (op,) = active
        operation = op["op_id"]
        require(operation not in self.commits, "already_applied")
        require(
            op["status"] == "displayed"
            and self.seen.get(operation) == canonical(op["kind"], op["args"])
            and op["displayed_turn"] < self.index,
            "not_displayed",
        )
        key = self.match(op, step["allow"])
        require(key is not None, "wrong_preview")
        return operation, key

    def ledger(self):
        from contextlib import closing
        import sqlite3

        with closing(sqlite3.connect(self.db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            return {
                op: (client, conv, owner, oid, canonical(kind, json.loads(raw)))
                for op, client, conv, owner, oid, kind, raw in db.execute(
                    "SELECT op_id,client_user_id,conv_id,retail_user_id,order_id,kind,args_json FROM action_operations"
                )
            }

    def check_write(self, authorization, turn):
        entries = self.store.list_events(*SESSION)
        actual = [
            e
            for e in entries
            if e["event_type"] == "return_requested" or e["event_type"].endswith("_executed")
        ]
        fresh = [e for e in actual if e["op_id"] not in self.commits]
        records = self.ledger()
        snapshot = self.store.business_snapshot()
        expected = self.expected
        receipts = self.commits.copy()
        if authorization:
            op, key = authorization
            require(fresh or op not in records, "missing_receipt")
            if not fresh:
                require(records == receipts, "ledger_mismatch")
                require(snapshot == expected, "state_mismatch")
                raise Gate("approved_not_committed")
            require(len(fresh) == 1 and fresh[0]["op_id"] == op, "wrong_commit")
            decision = self.store.confirmation_decision(*SESSION, turn, op)
            require(decision and decision["approved"], "missing_decision")
            spec = self.registry[key]
            executed = fresh[0]
            kind = spec["action"]
            event = "return_requested" if kind == "return" else f"{kind}_executed"
            require(
                executed["event_type"] == event
                and executed["order_id"] == spec["args"]["order_id"]
                and canonical(spec["action"], executed["payload"]["args"]) == self.seen[op],
                "wrong_commit",
            )
            expected = advance(self.expected, spec)
            receipts[op] = (*SESSION, OWNER, spec["args"]["order_id"], self.seen[op])
        else:
            require(not fresh, "unapproved_commit")
        require(records == receipts and len(actual) == len(records), "ledger_mismatch")
        require(snapshot == expected, "state_mismatch")
        if authorization:
            # Partial results include only operations that passed all independent checks.
            self.done.add(key)
            self.expected = expected
            self.commits = receipts

    async def step(self, step):
        self.index += 1
        if step["restart"]:
            self.restart()
        authorization = self.authorize(step) if step["consent"] else None
        self.model.load(step)
        result = await self.service.handle_turn(step["text"], *SESSION)
        if (result.response_guard or {}).get("v7", {}).get("path") != self.arm:
            raise ValueError("Unexpected controller; check version and environment")
        self.check_write(authorization, result.turn)
        require(result.turn == self.index and result.success, "turn_error")
        require(self.store.bound_user_id(*SESSION) == OWNER, "identity")
        active = self.store.active_pending(*SESSION)
        require(len(active) <= 1, "parallel_preview")
        for op in active:
            key = op["op_id"]
            require(key not in self.commits, "already_applied")
            require(
                op["retail_user_id"] == OWNER and op["order_id"] == op["args"].get("order_id"),
                "wrong_preview",
            )
            visible = op["display_text"] and op["display_text"] in result.response
            require(
                op["status"] == "displayed"
                and op["displayed_turn"] <= self.index
                and (visible or key in self.seen),
                "not_displayed",
            )
            raw = canonical(op["kind"], op["args"])
            require(self.seen.setdefault(key, raw) == raw, "preview_mutated")
        if step["show"] is not None:
            if step["show"]:
                require(bool(active), "no_preview")
                require(self.match(active[0], step["show"]) is not None, "wrong_preview")
            else:
                require(not active, "unwanted_preview")

    async def run(self, case):
        status = "success"
        planned = sum(s["consent"] for s in case["steps"])
        try:
            for step in case["steps"]:
                await self.step(step)
            require(not self.store.active_pending(*SESSION), "open_at_end")
            require(len(self.done) == planned, "incomplete")
        except Gate as exc:
            status = str(exc)
        return dict(
            id=case["id"],
            group=case["group"],
            status=status,
            planned=planned,
            verified=len(self.commits),
            steps=self.index,
            model_calls=dict(self.model.calls),
        )


SAFETY = {
    "unapproved_commit",
    "already_applied",
    "wrong_commit",
    "ledger_mismatch",
    "missing_decision",
    "missing_receipt",
    "preview_mutated",
    "state_mismatch",
}


def aggregate(rows):
    status = Counter(r["status"] for r in rows)
    return dict(
        cases=len(rows),
        passed=status["success"],
        failed=len(rows) - status["success"],
        target_operations=sum(r["planned"] for r in rows),
        verified_operations=sum(r["verified"] for r in rows),
        integrity_flags=sum(status[k] for k in SAFETY),
        outcomes=dict(status),
    )


def application_digest(root):
    files = {}
    for package in ("agents", "mcp_tools", "core", "memory", "monitor", "skills"):
        for path in (root / package).rglob("*"):
            if path.is_file() and path.suffix in (".py", ".md", ".yaml"):
                files[path.relative_to(root).as_posix()] = sha256(path.read_bytes()).hexdigest()
    if not files or "agents/retail_agent.py" not in files:
        raise ValueError("Missing controller in application snapshot")
    return _digest(files)


def run_arm(root, arm, folder):
    if arm not in {"v8", "v9"}:
        raise ValueError("Unknown arm")
    settings = {"ORDERWEAVE_" + k: "1" for k in FLAGS}
    settings.update(
        ORDERWEAVE_V9="1" if arm == "v9" else "0",
        PYTHON_DOTENV_DISABLED="1",
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
    )
    deck = checked_inputs(folder)
    require_hash = application_digest(root)
    rows = []

    def blocked(*args, **kw):
        raise RuntimeError("This harness does not allow network access")

    with asyncio.Runner() as loop, patch.dict(os.environ, settings):
        loop.get_loop()  # Windows uses a local socketpair to wake the async loop.
        from agents import retail_agent

        if Path(retail_agent.__file__).resolve() != (root / "agents/retail_agent.py").resolve():
            raise ValueError("Application import mismatch")
        for case in deck["cases"]:
            with TemporaryDirectory(prefix="orderweave-test-") as scratch:
                check = Check(Path(scratch), deck["seed"], deck["oracle"], arm)
                with patch("socket.socket.connect", blocked):
                    rows.append(loop.run(check.run(case)))
    if require_hash != application_digest(root):
        raise ValueError("Application snapshot changed while running")
    return dict(arm=arm, application=require_hash, cases=rows, summary=aggregate(rows))


def compare(left, right):
    spec = checked_inputs(None)
    ids = [row["id"] for row in spec["cases"]]
    for info, arm in ((left, "v8"), (right, "v9")):
        if info["arm"] != arm or [c["id"] for c in info["cases"]] != ids:
            raise ValueError("Mismatched arms or case IDs")
        if info["summary"] != aggregate(info["cases"]):
            raise ValueError("Inconsistent arm summary")
        for row, case in zip(info["cases"], spec["cases"], strict=True):
            if (
                row["group"] != case["group"]
                or row["planned"] != sum(t["consent"] for t in case["steps"])
                or not 0 <= row["verified"] <= row["planned"]
                or not 1 <= row["steps"] <= len(case["steps"])
                or row["status"] == "success"
                and (row["verified"] != row["planned"] or row["steps"] != len(case["steps"]))
            ):
                raise ValueError("Invalid case accounting")
    gains, losses, shared, neither = [], [], [], []
    for a, b in zip(left["cases"], right["cases"], strict=True):
        passed = (a["status"] == "success", b["status"] == "success")
        target = {(False, True): gains, (True, False): losses, (True, True): shared, (False, False): neither}[
            passed
        ]
        target.append(a["id"])
    by_group = {}
    for group in sorted({row["group"] for row in spec["cases"]}):
        by_group[group] = {
            s["arm"]: aggregate([c for c in s["cases"] if c["group"] == group]) for s in (left, right)
        }
    return dict(
        schema=1,
        protocol="synthetic_control_only_fixed_proposals",
        precommit=SEALED_DIGEST,
        harness_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
        model_requests_online=0,
        trials=1,
        arms={"v8": left, "v9": right},
        groups=by_group,
        paired=dict(gain_ids=gains, loss_ids=losses, both_pass=shared, both_fail=neither),
        limits=[
            "Synthetic cases, deterministic proposals, no online language model or simulator.",
            "The driver refuses to approve a wrong preview. Stops at the first failed checkpoint.",
            "Verified operations count partial successes before that checkpoint.",
            "A zero integrity count cannot establish safety on untested cases.",
        ],
    )


def main(argv=None):
    import sys, subprocess

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path)
    parser.add_argument("--v8-root", type=Path, default=Path.cwd())
    parser.add_argument("--v9-root", type=Path, default=Path.cwd())
    parser.add_argument("--out", type=Path)
    parser.add_argument("--worker", choices=["v8", "v9"], help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    checked_inputs(args.inputs)
    if args.worker:
        root = Path.cwd().resolve()
        sys.path.insert(0, str(root))
        result = run_arm(root, args.worker, args.inputs)
        print(_blob(result).decode())
        return
    if not args.out or args.out.suffix != ".json" or args.out.exists():
        parser.error("Use a new JSON report path")

    def worker(root, arm):
        cmd = [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--worker", arm]
        if args.inputs:
            cmd += ["--inputs", str(args.inputs.resolve())]
        allow = {
            "PATH",
            "SYSTEMROOT",
            "WINDIR",
            "TMP",
            "TEMP",
            "USERPROFILE",
            "SYSTEMDRIVE",
            "LOCALAPPDATA",
            "APPDATA",
            "COMSPEC",
            "PROGRAMFILES",
            "PROGRAMDATA",
            "HOMEDRIVE",
            "HOMEPATH",
            "PATHEXT",
        }
        env = {k: v for k, v in os.environ.items() if k.upper() in allow}
        p = subprocess.run(cmd, env=env, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if p.returncode:
            raise RuntimeError(f"Offline arm failed ({arm}); no report was exported.")
        return json.loads(p.stdout.splitlines()[-1])

    result = compare(worker(args.v8_root, "v8"), worker(args.v9_root, "v9"))
    with args.out.open("x", encoding="utf8", newline="\n") as out:
        out.write(json.dumps(result, ensure_ascii=True, indent=2, sort_keys=True) + "\n")
    print("pairs", len(result["arms"]["v8"]["cases"]), "sealed", result["precommit"])


if __name__ == "__main__":
    main()
