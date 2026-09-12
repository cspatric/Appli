"""What a resume costs to make, and what it is sold for.

The numbers, so nobody has to reverse-engineer them from the prices.

A generation costs one model call plus one LaTeX compilation. Measured against
the current prompt — the whole profile, the schema and a posting — Claude Haiku
answers for about **$0.012**. Rounded to **$0.05** here, which carries the
retries, the compilation, the storage and the share of infrastructure a single
generation is responsible for. Four times the measured cost is deliberate: a
price built on the best case is a price that stops working on a bad month.

At R$5.60 to the dollar that is **R$0.28 per resume**, and every plan below is
priced off it. The margin column is what is left after the model is paid.

Why credits and not a monthly subscription. Looking for work is a burst: someone
generates thirty resumes across six weeks and then disappears for two years. A
subscription bills them for the silence and loses them the month after they are
hired; credits match what they actually do, and they cannot be exhausted by one
user who found the tool useful in an unusual way. The monthly plan exists anyway,
for the people who prefer a fixed line on the card.

Prices sit under a month of Rezi ($29) or Enhancv ($24.99). Fifty resumes for
R$59.90 is a whole job search for less than one month of a competitor.
"""

from __future__ import annotations

from dataclasses import dataclass

#: What one generation costs us, in cents of BRL. Model call, compilation, and
#: the overhead each generation is responsible for.
#: What one generation costs us, in cents of BRL.
#:
#: This is the assumption the catalogue was priced against, and it is now
#: measurable: `model_calls` stores the tokens of every call and the Billing
#: dashboard divides.
#:
#: The first measurement came out at **6.6 cents** and that number was wrong.
#: The model that writes the resume had no row in `model_prices`, so the view
#: read the most expensive call in the product as free -- see the note in
#: `prices.py`. Priced, the same rows say about **23 cents**, against the 28
#: assumed here. The estimate was close, not four times too pessimistic.
#:
#: So the headroom is thin rather than generous, and the two things that eat it
#: are visible in the same data: the retry cycle, which can double a
#: generation, and the judge, which is the dearest single call. Worst observed
#: was 65 cents for one resume. The dashboard is what says whether 28 still
#: holds; it is not a number to lower on a good week.
COST_PER_RESUME_CENTS = 28

#: Nobody is given credits for arriving.
#:
#: There were three, and the argument for them was the cost of proving the
#: product works. What it actually proved was that three generations is enough
#: to get a resume and leave, and the plan that advertised them -- "Teste,
#: grátis, três currículos, já incluso" -- was a price of zero on the only
#: thing this sells. An account now starts empty and the first credit is bought.
WELCOME_CREDITS = 0


@dataclass(frozen=True)
class Plan:
    """One thing a person can buy."""

    code: str
    name: str
    credits: int
    price_cents: int
    blurb: str

    #: How many monthly instalments this plan is delivered in.
    #:
    #: One for a plan bought and delivered at once. Twelve for the annual one,
    #: which grants ``credits`` every month for a year -- and is charged as a
    #: single sale split into twelve card instalments, not as a subscription.
    #: The difference matters: there is one payment to reconcile, not twelve,
    #: and nothing to cancel or retry when a card expires in month seven.
    months: int = 1

    #: The one the page points at. Exactly one plan should carry it.
    highlighted: bool = False

    @property
    def recurring(self) -> bool:
        """Whether the credits arrive over time rather than all at once."""
        return self.months > 1

    @property
    def total_credits(self) -> int:
        """Everything this plan eventually grants."""
        return self.credits * self.months

    @property
    def instalment_cents(self) -> float:
        """What one card instalment comes to. The number the page prints."""
        return self.price_cents / self.months if self.months else self.price_cents

    @property
    def price_per_resume_cents(self) -> float:
        return self.price_cents / self.total_credits if self.total_credits else 0

    @property
    def cost_cents(self) -> int:
        """What the credits in this plan cost us to honour."""
        return self.total_credits * COST_PER_RESUME_CENTS

    @property
    def margin(self) -> float:
        """Share of the price that is not the cost of making the resumes."""
        if not self.price_cents:
            return 0.0

        return (self.price_cents - self.cost_cents) / self.price_cents


#: The catalogue. Code, not a table: prices change with a deploy and a release
#: note, not with an UPDATE nobody can find the reason for six months later.
PLANS: tuple[Plan, ...] = (
    Plan(
        code='starter',
        name='Início',
        credits=10,
        price_cents=2490,
        blurb='Para uma vaga específica que vale o esforço.',
    ),
    Plan(
        code='search',
        name='Busca ativa',
        credits=50,
        price_cents=5990,
        blurb='Uma busca inteira: cinquenta vagas, cada uma com o currículo dela.',
        highlighted=True,
    ),
    Plan(
        code='season',
        name='Temporada',
        credits=150,
        price_cents=11990,
        blurb='Quem se candidata todo dia, por meses.',
    ),
    Plan(
        code='monthly',
        name='Anual',
        credits=40,
        # The year, in full: twelve instalments of R$ 39,90. Charged as one sale
        # split across twelve card instalments rather than as a subscription --
        # see `months`.
        price_cents=47880,
        months=12,
        blurb='Quarenta créditos todo mês, durante um ano.',
    ),
)

PLANS_BY_CODE = {plan.code: plan for plan in PLANS}


def find_plan(code: str) -> Plan | None:
    return PLANS_BY_CODE.get(code)
