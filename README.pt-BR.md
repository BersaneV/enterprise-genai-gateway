# Enterprise GenAI Gateway

[English](README.md) · [Simular uma aprovação](https://bersanev.github.io/playground/#approval) · [Estudo de caso e vídeo](https://bersanev.github.io/projects/enterprise-genai-gateway/)

O sistema compara documentos com requisitos de conformidade. Um supervisor em Python coordena pesquisa, análise e redação com Strands Agents. Dois servidores MCP fornecem busca e ferramentas. A abertura de um chamado depende de aprovação humana.

![Arquitetura da revisão](docs/review-flow.png)

## Experimente

O playground simula decisões no navegador sem criar chamados. A [transcrição](evals/reports/slice-04/demo-transcript.md) mostra uma execução com modelos locais. O [guia em inglês](README.md#try-a-review) inclui um exemplo em Python para inspecionar os resultados sem baixar modelos.

Para executar a pilha local, prepare Docker com Compose, Python 3.12, uv, Node.js 22 e Ollama. Reserve cerca de 22 GB para os modelos, além do espaço dos serviços.

```sh
make install
make up
make models
make doctor
make install-local
make demo-ingest
make demo-agents ATTEMPTS=3
```

Use um ambiente descartável. O ensaio atualiza relatórios e usa um serviço simulado de chamados. Encerre os serviços com `make down`.

## Resultados e limites

Nas seis execuções registradas, cada aprovação criou um chamado e as três recusas mantiveram a contagem. A pesquisa deixou de recuperar a política correta em um caso. Verificar a decisão humana e verificar a fonte são tarefas distintas.

No [comparativo de modelos](evals/reports/slice-05a/bench.md), o Qwen passou em 18 de 19 questões pontuadas, o Granite em 17 e o GPT-OSS em 16. Os custos são ilustrativos. Os testes locais não comprovam uma implantação na AWS.

A branch principal inclui ingestão, busca, agentes, controle de acesso, roteamento e resiliência. O [mapa de implementação](ROADMAP.md) separa o que está em desenvolvimento. Consulte as [decisões técnicas](docs/DECISIONS.md), o [guia de contribuição](CONTRIBUTING.md) e a [licença MIT](LICENSE).
