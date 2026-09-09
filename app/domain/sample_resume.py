"""Ana Júlia Marques, who does not exist.

The template picker has to answer one question -- *what does this page look
like* -- and it used to answer it with the visitor's own records. That was
wrong twice.

**It answered the wrong question.** Somebody choosing a layout on their first
visit has an empty profile, so the honest preview of every layout was a blank
sheet with their name on it. The person with the most to gain from looking saw
the least.

**And it read a profile to draw a font.** The preview is the only place in the
application that rendered somebody's name, phone number and job history for a
reason that had nothing to do with them. Every read of a profile is a read that
has to be bound to the right account, and this one bought nothing with that
risk.

So the example is one fictional person, the same for everybody, and the picker
is a picture of a finished resume rather than a picture of an empty one.

Rules for the data, because "made up" is not the same as "safe to print":

- the domains are ``exemplo``/``example``, which cannot be registered as shown;
- the phone is ``(11) 90000-0000``, a Brazilian mobile prefix that is not
  assignable, so it does not ring for a real person;
- the employers and the project are invented, and the university and the
  certificate are real institutions attributed to a fictional graduate, which is
  how a sample resume reads as a resume;
- the numbers in the bullets are specific, because vague bullets are what a bad
  resume looks like and this page is also a demonstration of a good one.

Three languages, and the *content* is translated rather than only the labels: an
English-labelled resume with Portuguese bullets under it looks like a bug in the
product, which is the opposite of what a preview is for.

Implements ``ProfileReader`` -- read-only, in memory, no account. The writer side
does not exist here on purpose: nothing may edit the example.
"""

from __future__ import annotations

from typing import Any

from .models import ProfileMaterial

#: What every language falls back to. Not a fourth translation: the picker only
#: ever asks for one of the three the interface is written in.
FALLBACK = 'en'

#: Contact details, which are the same in every language except the job title.
CONTACT = {
    'name': 'Ana Júlia Marques',
    'email': 'ana.julia@exemplo.com',
    'phone': '+55 (11) 90000-0000',
    'linkedin': 'linkedin.com/in/ana-julia-exemplo',
    'github': 'github.com/anajulia-exemplo',
    'website': 'anajulia.exemplo.dev',
}

TITLES = {
    'pt': 'Desenvolvedora de Software',
    'en': 'Software Developer',
    'es': 'Desarrolladora de Software',
}

#: The summary paragraph, which says what this page is instead of pretending to
#: be a real one. It is the one part of a resume that a generation writes from
#: scratch, so an example that filled it with plausible prose would be inventing
#: a claim in order to demonstrate a typeface.
NOTE = {
    'pt': (
        'Exemplo deste modelo. O nome e todos os dados desta página são fictícios — eles estão '
        'aqui só para mostrar como o texto se acomoda. Quando você gerar de verdade, entram os '
        'seus dados, e este parágrafo é escrito para a vaga que você colar.'
    ),
    'en': (
        'An example of this layout. The name and every detail on this page are fictional — they '
        'are here to show how the text sits on it. In a real generation your own records go in, '
        'and this paragraph is written for the posting you paste.'
    ),
    'es': (
        'Ejemplo de esta plantilla. El nombre y todos los datos de esta página son ficticios: '
        'están aquí solo para mostrar cómo se acomoda el texto. En una generación real entran '
        'tus datos, y este párrafo se escribe para la vacante que pegues.'
    ),
}

SKILLS = {
    'pt': {
        'Linguagens': 'Python, TypeScript, SQL',
        'Backend': 'FastAPI, Django, PostgreSQL, Redis',
        'Infraestrutura': 'Docker, AWS, GitHub Actions, Terraform',
    },
    'en': {
        'Languages': 'Python, TypeScript, SQL',
        'Backend': 'FastAPI, Django, PostgreSQL, Redis',
        'Infrastructure': 'Docker, AWS, GitHub Actions, Terraform',
    },
    'es': {
        'Lenguajes': 'Python, TypeScript, SQL',
        'Backend': 'FastAPI, Django, PostgreSQL, Redis',
        'Infraestructura': 'Docker, AWS, GitHub Actions, Terraform',
    },
}

SPOKEN = {
    'pt': ['Português (nativo)', 'Inglês (avançado)', 'Espanhol (intermediário)'],
    'en': ['Portuguese (native)', 'English (advanced)', 'Spanish (intermediate)'],
    'es': ['Portugués (nativo)', 'Inglés (avanzado)', 'Español (intermedio)'],
}

EXPERIENCE: dict[str, list[dict[str, Any]]] = {
    'pt': [
        {
            'organization': 'Órbita Tecnologia',
            'title': 'Desenvolvedora Backend',
            'period': '2023 — presente',
            'description': (
                'Reescreveu o serviço de cobrança em FastAPI e Postgres: a resposta caiu de '
                '1,2 s para 180 ms e o fechamento mensal deixou de falhar. Levou a cobertura de '
                'testes de 34% para 81% no caminho.'
            ),
        },
        {
            'organization': 'Estúdio Vega',
            'title': 'Desenvolvedora Full-stack',
            'period': '2021 — 2023',
            'description': (
                'Tirou o painel de pedidos do protótipo e o colocou em produção para 4 mil '
                'lojistas, com fila em Celery para os relatórios que travavam a página.'
            ),
        },
        {
            'organization': 'Casa Zero Software',
            'title': 'Estagiária de Desenvolvimento',
            'period': '2020 — 2021',
            'description': (
                'Automatizou a importação de planilhas que três pessoas faziam à mão, devolvendo '
                'cerca de 12 horas por semana ao time de operações.'
            ),
        },
    ],
    'en': [
        {
            'organization': 'Órbita Tecnologia',
            'title': 'Backend Developer',
            'period': '2023 — present',
            'description': (
                'Rewrote the billing service on FastAPI and Postgres: responses went from 1.2 s '
                'to 180 ms and the monthly close stopped failing. Took test coverage from 34% to '
                '81% along the way.'
            ),
        },
        {
            'organization': 'Estúdio Vega',
            'title': 'Full-stack Developer',
            'period': '2021 — 2023',
            'description': (
                'Took the orders dashboard from prototype to production for 4,000 shopkeepers, '
                'moving the reports that used to block the page onto a Celery queue.'
            ),
        },
        {
            'organization': 'Casa Zero Software',
            'title': 'Development Intern',
            'period': '2020 — 2021',
            'description': (
                'Automated the spreadsheet import three people used to do by hand, giving the '
                'operations team back around 12 hours a week.'
            ),
        },
    ],
    'es': [
        {
            'organization': 'Órbita Tecnologia',
            'title': 'Desarrolladora Backend',
            'period': '2023 — actualidad',
            'description': (
                'Reescribió el servicio de cobros en FastAPI y Postgres: la respuesta bajó de '
                '1,2 s a 180 ms y el cierre mensual dejó de fallar. La cobertura de pruebas pasó '
                'de 34% a 81% en el camino.'
            ),
        },
        {
            'organization': 'Estúdio Vega',
            'title': 'Desarrolladora Full-stack',
            'period': '2021 — 2023',
            'description': (
                'Llevó el panel de pedidos de prototipo a producción para 4 mil comercios, con '
                'una cola en Celery para los informes que bloqueaban la página.'
            ),
        },
        {
            'organization': 'Casa Zero Software',
            'title': 'Practicante de Desarrollo',
            'period': '2020 — 2021',
            'description': (
                'Automatizó la importación de planillas que tres personas hacían a mano, '
                'devolviendo unas 12 horas por semana al equipo de operaciones.'
            ),
        },
    ],
}

PROJECTS: dict[str, list[dict[str, Any]]] = {
    'pt': [
        {
            'title': 'Pauta',
            'date': '2024',
            'link': 'github.com/anajulia-exemplo/pauta',
            'description': (
                'Leitor offline em React Native que sincroniza por diferenças; 2 mil instalações '
                'e nota 4,6 na loja.'
            ),
        },
        {
            'title': 'Vitrine',
            'date': '2023',
            'link': 'github.com/anajulia-exemplo/vitrine',
            'description': (
                'Gerador de catálogo estático para pequenos comércios, usado por 40 lojas e '
                'publicado como pacote no PyPI.'
            ),
        },
    ],
    'en': [
        {
            'title': 'Pauta',
            'date': '2024',
            'link': 'github.com/anajulia-exemplo/pauta',
            'description': (
                'An offline reader in React Native that syncs by diffing; 2,000 installs and 4.6 '
                'stars on the store.'
            ),
        },
        {
            'title': 'Vitrine',
            'date': '2023',
            'link': 'github.com/anajulia-exemplo/vitrine',
            'description': (
                'A static catalogue generator for small shops, used by 40 of them and published '
                'as a package on PyPI.'
            ),
        },
    ],
    'es': [
        {
            'title': 'Pauta',
            'date': '2024',
            'link': 'github.com/anajulia-exemplo/pauta',
            'description': (
                'Lector offline en React Native que sincroniza por diferencias; 2 mil '
                'instalaciones y 4,6 estrellas en la tienda.'
            ),
        },
        {
            'title': 'Vitrine',
            'date': '2023',
            'link': 'github.com/anajulia-exemplo/vitrine',
            'description': (
                'Generador de catálogo estático para comercios pequeños, usado por 40 tiendas y '
                'publicado como paquete en PyPI.'
            ),
        },
    ],
}

EDUCATION: dict[str, list[dict[str, Any]]] = {
    'pt': [
        {
            'title': 'Bacharelado em Ciência da Computação',
            'organization': 'Universidade Federal do ABC',
            'period': '2017 — 2021',
        },
    ],
    'en': [
        {
            'title': 'BSc in Computer Science',
            'organization': 'Universidade Federal do ABC',
            'period': '2017 — 2021',
        },
    ],
    'es': [
        {
            'title': 'Licenciatura en Ciencias de la Computación',
            'organization': 'Universidade Federal do ABC',
            'period': '2017 — 2021',
        },
    ],
}

CERTIFICATES: dict[str, list[dict[str, Any]]] = {
    'pt': [
        {
            'title': 'AWS Certified Developer — Associate',
            'organization': 'Amazon Web Services',
            'period': '2024',
        },
        {
            'title': 'Arquitetura de Software Distribuído',
            'organization': 'Alura',
            'period': '2023',
        },
    ],
    'en': [
        {
            'title': 'AWS Certified Developer — Associate',
            'organization': 'Amazon Web Services',
            'period': '2024',
        },
        {
            'title': 'Distributed Software Architecture',
            'organization': 'Alura',
            'period': '2023',
        },
    ],
    'es': [
        {
            'title': 'AWS Certified Developer — Associate',
            'organization': 'Amazon Web Services',
            'period': '2024',
        },
        {
            'title': 'Arquitectura de Software Distribuido',
            'organization': 'Alura',
            'period': '2023',
        },
    ],
}


def _for(table: dict[str, Any], language: str) -> Any:
    return table.get(language, table[FALLBACK])


class SampleProfile:
    """The fictional profile the template examples are built from.

    ``for_owner`` answers with itself, and that is the whole point rather than a
    shortcut: there is no account behind this data, so there is no account it
    could be bound to the wrong one of.
    """

    def for_owner(self, owner: str | None) -> SampleProfile:
        return self

    def header(self, language: str) -> dict[str, str]:
        return {**CONTACT, 'title': _for(TITLES, language)}

    def skills(self) -> dict[str, str]:
        """The families, in the fallback language.

        ``ProfileReader.skills`` takes no language because a real profile stores
        one label per family and translates it on the way out. This data has
        three sets of labels, so the example asks ``skills_in`` instead and this
        method exists to satisfy the port for callers that do not care.
        """
        return dict(SKILLS[FALLBACK])

    def skills_in(self, language: str) -> dict[str, str]:
        """The families with the labels of one language."""
        return dict(_for(SKILLS, language))

    def roadmap(self) -> list[dict[str, Any]]:
        # A resume may only claim what a profile can back, and a roadmap is a
        # list of things somebody does *not* know yet. Empty here, and empty is
        # the correct answer rather than a gap.
        return []

    def spoken_languages(self, language: str) -> list[str]:
        return list(_for(SPOKEN, language))

    def languages(self) -> list[dict[str, object]]:
        """The sample's lines as names. It is a fictional person on a preview."""
        return [{'name': {'en': line}, 'level': ''} for line in _for(SPOKEN, 'en')]

    def material(self, language: str) -> ProfileMaterial:
        return ProfileMaterial(
            experience=[dict(one) for one in _for(EXPERIENCE, language)],
            education=[dict(one) for one in _for(EDUCATION, language)],
            courses=[],
            certificates=[dict(one) for one in _for(CERTIFICATES, language)],
            projects=[dict(one) for one in _for(PROJECTS, language)],
        )

    def raw(self) -> dict[str, Any]:
        """Every translation at once, which only the fidelity check reads.

        Nothing checks the fidelity of an example -- no model wrote it -- so this
        exists to satisfy the port and is built from the same tables rather than
        from a second copy that could disagree with them.
        """
        return {
            'header': {**CONTACT, 'title': TITLES},
            'skills': SKILLS,
            'languages': SPOKEN,
            'experience': EXPERIENCE,
            'education': EDUCATION,
            'certificates': CERTIFICATES,
            'projects': PROJECTS,
        }
