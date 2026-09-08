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
#: dashboard divides. The first measurement came out at **6.6 cents**, against
#: the 28 assumed here -- the estimate was 4.3x too pessimistic, which means
#: every margin below is better than it claims rather than worse.
#:
#: It is deliberately not corrected to 6.6. A price built on the best number
#: the vendors have ever charged is a price that breaks the first time a model
#: gets more expensive or a posting comes in three times longer than average,
#: and the retry cycle can double a generation's cost on its own. The gap is
#: headroom, and the dashboard is what says whether it is still there.
COST_PER_RESUME_CENTS = 28

#: Given on sign-up, once. The cost of proving the product works — which, here,
#: means showing somebody a resume that was checked against their own profile.
WELCOME_CREDITS = 3


@dataclass(frozen=True)
class Plan:
    """One thing a person can buy."""

    code: str
    name: str
    credits: int
    price_cents: int
    blurb: str

    #: Charged again every month, rather than bought once.
    recurring: bool = False

    #: The one the page points at. Exactly one plan should carry it.
    highlighted: bool = False

    @property
    def price(self) -> float:
        return self.price_cents / 100

    @property
    def price_per_resume_cents(self) -> float:
        return self.price_cents / self.credits if self.credits else 0

    @property
    def cost_cents(self) -> int:
        """What the credits in this plan cost us to honour."""
        return self.credits * COST_PER_RESUME_CENTS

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
        code='free',
        name='Teste',
        credits=WELCOME_CREDITS,
        price_cents=0,
        blurb='Três currículos para ver se serve. Sem cartão.',
    ),
    Plan(
        code='starter',
        name='Início',
        credits=15,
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
        name='Assinatura',
        credits=40,
        price_cents=3990,
        blurb='Quarenta créditos todo mês, enquanto durar a procura.',
        recurring=True,
    ),
)

PLANS_BY_CODE = {plan.code: plan for plan in PLANS}

#: Bought credits last a year. Long enough that nobody loses what they paid for
#: between two job searches, short enough that the liability does not sit on the
#: books forever.
CREDIT_VALIDITY_DAYS = 365


def find_plan(code: str) -> Plan | None:
    return PLANS_BY_CODE.get(code)
