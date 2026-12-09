# Fluxo dos agentes de IA (LangGraph)

O grafo vive em [`app/application/selection_graph.py`](../app/application/selection_graph.py)
(`GraphContentSelector`) e ocupa apenas a primeira metade idempotente de
`GenerateResume`: escolher o conteúdo. A compilação do PDF fica fora dele, de
propósito — é o que permite ao Celery reentregar a task sem pagar a mesma
chamada de modelo duas vezes.

> Versão editável: [`selection-graph.excalidraw`](selection-graph.excalidraw).
> No [excalidraw.com](https://excalidraw.com): menu ☰ → *Open* → escolha o arquivo.
> De lá dá para exportar PNG/SVG e mexer no que quiser.

## O grafo

```mermaid
%%{init: {'theme': 'base', 'themeVariables': {'fontFamily': 'monospace', 'fontSize': '14px', 'primaryColor': '#f1f1f0', 'primaryTextColor': '#161616', 'primaryBorderColor': '#4a4a4a', 'secondaryColor': '#e2e2e1', 'tertiaryColor': '#fdfdfc', 'lineColor': '#767676', 'textColor': '#161616', 'mainBkg': '#f1f1f0', 'nodeBorder': '#4a4a4a', 'clusterBkg': '#fafaf9', 'clusterBorder': '#9a9a9a', 'edgeLabelBackground': '#fdfdfc', 'noteBkgColor': '#fdfdfc', 'noteTextColor': '#161616', 'noteBorderColor': '#9a9a9a', 'actorBkg': '#f1f1f0', 'actorBorder': '#4a4a4a', 'actorTextColor': '#161616', 'actorLineColor': '#9a9a9a', 'signalColor': '#4a4a4a', 'signalTextColor': '#161616', 'labelBoxBkgColor': '#f1f1f0', 'labelBoxBorderColor': '#4a4a4a', 'labelTextColor': '#161616', 'loopTextColor': '#161616', 'activationBkgColor': '#e2e2e1', 'activationBorderColor': '#4a4a4a', 'sequenceNumberColor': '#fdfdfc', 'transitionColor': '#767676', 'transitionLabelColor': '#161616', 'stateLabelColor': '#161616', 'specialStateColor': '#4a4a4a', 'stateBkg': '#f1f1f0', 'compositeBackground': '#fafaf9', 'altBackground': '#e2e2e1'}}}%%
flowchart TD
    START(["START<br/>select(posting, language, notes, owner, resume_id)"]) --> classify

    classify["<b>classify</b> — o portão<br/>ProviderChain barata (Nova Lite → Haiku)<br/>lê só os primeiros 1500 chars<br/>usage.purpose = 'classification'<br/><i>falha ⇒ aceita (fail open)</i>"]

    classify -->|"_gatekeep → accept"| retrieve
    classify -->|"_gatekeep → refuse"| refused(["END<br/>NotAJobPosting(refusal)"])

    retrieve["<b>retrieve</b> — sem modelo de texto<br/>ProfileReader.for_owner(owner).material(language)<br/>Retrieval.relevant(): embedding + vector store<br/><i>sem embedder/índice ⇒ material inteiro</i><br/>roda uma vez, fora do ciclo"]
    retrieve --> read

    read["<b>read</b> — julga o encaixe<br/>chain.structure(resume_read_schema)<br/>gaps, perguntas, áreas pontuadas<br/>usage.purpose = 'fit'<br/><i>falha ⇒ judgement = {} e a página vai sozinha</i>"]
    read -->|"gaps viram blocklist de palavras"| write

    write["<b>write</b> — escreve a página<br/>chain.structure(resume_page_schema)<br/>recebe material + blocklist + findings anteriores<br/>usage.purpose = 'selection', attempt = n"]
    write --> verify

    verify["<b>verify</b> — sem modelo<br/>FidelityChecker.check(payload + judgement)<br/>acha o que foi inventado: empresa, ano, skill<br/>e a contradição 'reivindica o próprio gap'"]
    verify --> decide{"_decide"}

    decide -->|"findings e attempts < MAX_ATTEMPTS (2)"| write
    decide -->|"sem findings, ou budget esgotado"| done(["END"])

    classify -.->|SelectionState| state[("SelectionState (TypedDict)<br/>is_posting, refusal, material, retrieved,<br/>payload, judgement, provider, findings, attempts")]
    retrieve -.-> state
    read -.-> state
    write -.-> state
    verify -.-> state

    style classify fill:#dcdcdb,stroke:#161616
    style read fill:#dcdcdb,stroke:#161616
    style write fill:#dcdcdb,stroke:#161616
    style retrieve fill:#fdfdfc,stroke:#161616
    style verify fill:#fdfdfc,stroke:#161616
    style state fill:#fdfdfc,stroke:#767676,stroke-dasharray: 4 3
```

Nó cinza = gasta uma chamada de modelo. Nó branco = determinístico.

## Depois do grafo, ainda dentro de `select()`

```mermaid
%%{init: {'theme': 'base', 'themeVariables': {'fontFamily': 'monospace', 'fontSize': '14px', 'primaryColor': '#f1f1f0', 'primaryTextColor': '#161616', 'primaryBorderColor': '#4a4a4a', 'secondaryColor': '#e2e2e1', 'tertiaryColor': '#fdfdfc', 'lineColor': '#767676', 'textColor': '#161616', 'mainBkg': '#f1f1f0', 'nodeBorder': '#4a4a4a', 'clusterBkg': '#fafaf9', 'clusterBorder': '#9a9a9a', 'edgeLabelBackground': '#fdfdfc', 'noteBkgColor': '#fdfdfc', 'noteTextColor': '#161616', 'noteBorderColor': '#9a9a9a', 'actorBkg': '#f1f1f0', 'actorBorder': '#4a4a4a', 'actorTextColor': '#161616', 'actorLineColor': '#9a9a9a', 'signalColor': '#4a4a4a', 'signalTextColor': '#161616', 'labelBoxBkgColor': '#f1f1f0', 'labelBoxBorderColor': '#4a4a4a', 'labelTextColor': '#161616', 'loopTextColor': '#161616', 'activationBkgColor': '#e2e2e1', 'activationBorderColor': '#4a4a4a', 'sequenceNumberColor': '#fdfdfc', 'transitionColor': '#767676', 'transitionLabelColor': '#161616', 'stateLabelColor': '#161616', 'specialStateColor': '#4a4a4a', 'stateBkg': '#f1f1f0', 'compositeBackground': '#fafaf9', 'altBackground': '#e2e2e1'}}}%%
flowchart LR
    A(["final = graph.invoke(...)"]) --> B{"is_posting is False?"}
    B -->|sim| C(["raise NotAJobPosting"])
    B -->|não| D["merge: {**payload, **judgement}<br/>as duas metades não compartilham chaves"]
    D --> E["ResumeContent.from_model_output()"]
    E --> F{"summary vazio?"}
    F -->|sim| G(["raise MalformedContent"])
    F -->|não| H["content.provider = qual link respondeu"]
    H --> I["fidelity.drop_covered_gaps()<br/>gap que o perfil já cobre não é gap — aritmética, não pedido"]
    I --> J["fidelity.check() de novo<br/>findings como objetos reais na resposta"]
    J --> K(["ResumeContent"])
```

## As três cadeias, e por que a ordem difere

```mermaid
%%{init: {'theme': 'base', 'themeVariables': {'fontFamily': 'monospace', 'fontSize': '14px', 'primaryColor': '#f1f1f0', 'primaryTextColor': '#161616', 'primaryBorderColor': '#4a4a4a', 'secondaryColor': '#e2e2e1', 'tertiaryColor': '#fdfdfc', 'lineColor': '#767676', 'textColor': '#161616', 'mainBkg': '#f1f1f0', 'nodeBorder': '#4a4a4a', 'clusterBkg': '#fafaf9', 'clusterBorder': '#9a9a9a', 'edgeLabelBackground': '#fdfdfc', 'noteBkgColor': '#fdfdfc', 'noteTextColor': '#161616', 'noteBorderColor': '#9a9a9a', 'actorBkg': '#f1f1f0', 'actorBorder': '#4a4a4a', 'actorTextColor': '#161616', 'actorLineColor': '#9a9a9a', 'signalColor': '#4a4a4a', 'signalTextColor': '#161616', 'labelBoxBkgColor': '#f1f1f0', 'labelBoxBorderColor': '#4a4a4a', 'labelTextColor': '#161616', 'loopTextColor': '#161616', 'activationBkgColor': '#e2e2e1', 'activationBorderColor': '#4a4a4a', 'sequenceNumberColor': '#fdfdfc', 'transitionColor': '#767676', 'transitionLabelColor': '#161616', 'stateLabelColor': '#161616', 'specialStateColor': '#4a4a4a', 'stateBkg': '#f1f1f0', 'compositeBackground': '#fafaf9', 'altBackground': '#e2e2e1'}}}%%
flowchart TB
    subgraph gate["portão · ordenada por PREÇO (GATE_ORDER, fixo no código)"]
        direction LR
        g1["us.amazon.nova-lite-v1:0<br/>$0.06 / $0.24 por 1M"] -->|falhou| g2["gemini-flash-lite-latest<br/>$0.10 / $0.40 por 1M"]
        g2 -->|falhou| g3["claude-haiku-4-5<br/>$1.00 / $5.00 por 1M"]
    end

    subgraph sel["seleção · ordenada por QUALIDADE (LLM_CHAIN=claude,nova,gemini)"]
        direction LR
        s1["us.anthropic.claude-haiku-4-5-20251001-v1:0<br/>$1.00 / $5.00 por 1M"] -->|falhou| s2["us.amazon.nova-lite-v1:0<br/>$0.06 / $0.24 por 1M"]
        s2 -->|falhou| s3["gemini-flash-lite-latest<br/>$0.10 / $0.40 por 1M"]
    end

    subgraph emb["embedding · mesma largura obrigatória (1024d)"]
        direction LR
        e1["cohere.embed-multilingual-v3<br/>$0.10 por 1M · multilíngue"] -->|falhou| e2["amazon.titan-embed-text-v2:0<br/>$0.02 por 1M"]
    end

    classify -.-> gate
    retrieve -.-> emb
    read -.-> sel
    write -.-> sel
```

O portão não lê `LLM_CHAIN` de propósito: quem coloca Claude na frente por
qualidade não deve, por isso, comprar Claude para responder um booleano.

**O que derruba um elo:** exceção do provedor, payload vazio, resposta fora do
schema, ou `accept()` do chamador dizendo que aquilo não respondeu. Um `403` ou
`404` é logado como ERROR e não como warning — é `.env` errado, não outage, e vai
continuar errado amanhã. Se ninguém responde, `AllProvidersFailed` traz o que
cada elo alegou.

**O custo de uma geração:** 1 gate + 1 embedding + 1 read + 1–2 write.

## Onde isso aparece no Grafana

Cada nó abre um span (`graph.classify`, `graph.retrieve`, `graph.read`,
`graph.write`, `graph.verify`) dentro do span pai `resume.select`. Os atributos
`attempt`, `correcting`, `gate.accepted`, `retrieval.matches`,
`retrieval.records_before/after`, `tokens.input/output`, `model` e `provider`
são o que os dashboards `traces.json` e `billing.json` leem.
