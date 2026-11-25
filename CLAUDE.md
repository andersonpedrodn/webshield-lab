# Webshield

Trabalho de Segurança de Redes (IMD0703, UFRN).

## Ideia

Um proxy reverso que remove do HTML os caminhos de CSS e entrega o CSS por um
ID opaco e temporário, para dificultar a clonagem **automatizada** de páginas.

Limites: ele **não** impede cópia manual nem navegador real. O objetivo é
elevar o custo da clonagem, não eliminá-la.

## Estrutura

- `portal/` — site fictício (a origem)
- `webshield/` — o proxy
- `ataques/` — scripts de clonagem
- `medicacao/` — resultados das medições (nome atual da pasta no disco)
- `docs/` — documentação

## Cenários de teste

- **A** — portal sem proteção
- **B** — portal minificado + classes embaralhadas
- **C** — portal atrás do Webshield

## Regras

- Linguagem do proxy: Python (Flask + requests + BeautifulSoup).
- O usuário está aprendendo Python: avançar em passos pequenos, explicar cada
  passo e o código linha a linha, e parar em cada checkpoint para ele testar.
- Só o portal fictício local pode ser clonado. Nunca clonar site real.
- Nunca faça git add, git commit nem git push. Eu faço os commits.
  Quando um passo terminar, só me diga quais arquivos mudaram..
