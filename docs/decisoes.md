# Decisões do projeto

Registro das decisões que mudam a forma do sistema, com a alternativa que foi
descartada e o motivo. Ordem cronológica, mais recente no fim de cada fase.

## Fase 0 — Base visual e design system (27/11/2026)

Objetivo: trocar o frontend por um design system mobile-first, sem tocar em
regra de negócio e sem reescrever o que funciona.

### D1 — Jinja2 + Tailwind, CSS compilado versionado; HTMX adiado

- **Escolhido:** continuar em Jinja2 (o app já renderiza 16 telas assim) e
  adotar Tailwind como sistema de estilos.
- **Alternativas:** (A) SPA React/Next consumindo a API FastAPI; (B) manter o
  CSS atual e só reestilizar.
- **Motivo:** a SPA exigiria reescrever todas as telas e refazer o auth, que é
  sessão em cookie + CSRF por token no HTML — em SPA isso vira CORS, cookie
  cross-site e reimplementação de CSRF. Reestilizar sem utilitários manteria o
  CSS monolítico e a divergência de classes.
- **Compilação:** o Tailwind compila para `app/static/css/app.css`, que é
  **commitado**. A imagem `python:3.12-slim` não tem Node, então o deploy não
  depende de build de frontend. Depois de mudar template ou classe, rodar
  `npm run css` (ou `npm run css:watch` durante o desenvolvimento).
- **HTMX:** não entrou nesta fase porque nenhuma tela precisou de atualização
  parcial; o app já usa `fetch` pontual onde precisa. Entra na primeira fase
  que tiver interação parcial (por exemplo, revisão em lote).

### D2 — CSS sai de `base.html` e vira dois arquivos estáticos

Antes: 764 linhas de CSS dentro de `<style>` no `base.html`, nenhum
`StaticFiles`, nenhuma folha extra possível. Agora:

- `app/static/css/legado.css`: o CSS antigo, extraído **sem alteração**.
- `app/static/css/app.css`: saída compilada do design system.

As telas ainda não migradas continuam com a aparência atual; a migração é
página a página, sem big bang. `legado.css` desaparece quando a última tela
estiver no design system.

### D3 — Preflight do Tailwind desligado

`entrada.css` importa apenas `theme.css` e `utilities.css`. O preflight
(reset global) zeraria tipografia de listas e títulos das telas antigas no meio
da migração. A base do design system é aplicada pelos próprios componentes.

### D4 — Tokens

- **Cores:** mantida a paleta escura do produto (`#111014` de fundo,
  `#f078ad` de destaque). O texto secundário passou de `#aaa1ad` para
  `#b3aab6`, que passa em AA sobre a superfície `#19171d`.
- **Tipografia:** pilha do sistema. O CSS antigo declarava `Inter` mas nunca
  baixava a fonte — todo mundo já via a fonte do sistema. Carregar webfont
  externa adicionaria requisição de terceiro sem ganho garantido.
- **Alvo de toque:** botões e inputs com 44px de altura mínima; input com
  `font-size: 1rem` para o iOS não dar zoom ao focar.

### D5 — Navegação: cinco itens, barra inferior no celular

Mapeamento dos itens pedidos para as rotas que existem:

| Item | Rota | Observação |
| --- | --- | --- |
| Painel | `/` | |
| Revisão | `/valida` | |
| Remoções | `/valida?status=leaked` | **Não existe página própria de remoções.** Aponta para a fila de vazados até a fase de takedown. |
| Histórico | `/execucoes` | Só para admin: a rota é restrita. Cliente vê quatro itens. |
| Configurações | `/perfil-busca` | Perfil e conta. |

Busca na web, Usuários, Domínios e Análise ficam na seção secundária
"Operação" da lateral (desktop) e no menu "Mais" (celular). No celular a
navegação principal é uma barra fixa inferior com `aria-current="page"`; no
desktop é uma lateral fixa. O hambúrguer antigo foi removido.

### D6 — `/dev/componentes` desligada por padrão

A vitrine só responde quando `APP_ENV` é `dev`, `development` ou `local`, ou
quando `DEV_COMPONENTES=1`. Em produção nenhuma dessas variáveis existe, então
a rota devolve 404 — não depende de ninguém lembrar de desligar. Além disso
exige admin. O `compose.yaml` define `APP_ENV=development` para o ambiente
local.

### D7 — Middleware libera `/static/`

O `AutenticacaoMiddleware` redirecionava qualquer caminho não público para
`/login`, o que impediria o CSS de carregar na própria tela de login. Caminhos
sob `/static/` passam direto. Nenhuma outra regra de autenticação mudou.

### D8 — Componentes em macros Jinja + um JS pequeno

Os componentes são macros em `app/templates/componentes/` (botão, badge, cartão,
campo, tabela responsiva, lista, estado vazio, skeleton, modal, toast), porque
antes não havia nenhum `{% include %}` e o mesmo botão era copiado em cada tela.
O comportamento (modal com foco preso e Esc, toast) fica em
`app/static/js/ui.js`, sem dependência externa.

### D9 — Sem migração de banco

Esta fase não cria nem altera tabela. Nada de `ALTER TABLE`, nenhum dado
existente é tocado.

## Fase 1 — Onboarding e perfis monitorados

### D10 — Perfis, variações e páginas oficiais são a fonte única

Três tabelas novas, sempre lidas por `criadora_id` (que referencia
`users(id)`, o mesmo dono usado por `busca_execucao`/`arroba_descoberto`):

- `perfil_monitorado (criadora_id, plataforma, arroba, status)` — `status` é
  `ativo` ou `pausado`. O par (plataforma, arroba) é único por criadora.
- `nome_variante (criadora_id, texto, ativo, origem)` — `origem` guarda
  `gerada` (sugestão de `gerar_variantes_nome`) ou `manual`.
- `pagina_oficial (criadora_id, url, dominio, origem)` — `origem` `manual`,
  `bio` (links da bio do Instagram, materializados ao registrar o perfil) ou
  `valida` (quando a criadora marca um resultado como oficial).

`user_official_sites` foi descartada (`DROP TABLE IF EXISTS` no DDL): manter
duas listas do mesmo dado já tinha gerado divergência. Como o usuário autorizou
descartar os dados antigos, os links da bio e as marcações da Valida se
reconstroem sozinhos pelos fluxos existentes.

### D11 — Wizard em `/onboarding`, retomável por `?passo=`

O cadastro (quando a conta já fica ativa) redireciona para `/onboarding`. O
passo atual é derivado dos dados salvos, não de um estado no servidor:

1. concluído quando existe ao menos um `perfil_monitorado`;
2. concluído quando existe `nome_variante` ou quando a criadora já passou pela
   etapa (`onboarding_variantes_vistas`, em `app_settings`) — variações são
   opcionais, então passar por ela basta;
3. concluído com `pagina_oficial` ou com "Pular esta etapa"
   (`onboarding_oficiais_puladas`);
4. concluído no botão "Só concluir"/"Fazer primeira busca"
   (`onboarding_concluido`).

O wizard não é obrigatório: "/" continua acessível e a configuração pode ser
retomada em `/configuracoes/perfis`.

### D12 — Pontuação usa só variantes ativas

`fluxo_busca.dados_do_perfil` lê `perfil_monitorado` (só ativos) e
`nome_variante` (só ativas). Contas que ainda não têm nenhuma linha de variante
caem no comportamento antigo (`gerar_variantes_nome` a partir dos arrobas), para
que a busca delas não quebre durante a transição. Arroba pausado não entra na
busca, mas continua listado em Configurações.

### D13 — Limites em configuração

`PERFIS_MONITORADOS_LIMITE` (ambiente) → `app_settings.perfis_monitorados_limite`
→ padrão 5. Páginas oficiais: 20 por conta (`LIMITE_PAGINAS`, constante). Ao
atingir o limite, o POST volta ao passo 1 com a mensagem, sem 500. As páginas
oficiais são comparadas por URL normalizada (prefixo de caminho), então só a
própria página e o que está dentro dela é ignorado.

### D14 — Normalização da página oficial

`normalizar_pagina` usa `pontuacao.normalizar_url` (https, host minúsculo, sem
`www.`, sem parâmetros de rastreio) e ainda remove consulta e fragmento, porque
a mesma página oficial não deixa de ser oficial por causa de `?hl=pt`. O
domínio é guardado à parte para exibição e para a checagem de "mesmo site".

### D15 — Script de migração acompanha as tabelas

`scripts/migrar_sqlite_para_postgres.py` passou a copiar `perfil_monitorado`,
`nome_variante` e `pagina_oficial` e deixou de copiar `user_official_sites`.
O `excluir_usuario` também deixou de atualizar essa tabela removida.

### D16 — Primeira busca é manual e sem agendamento

O botão "Fazer primeira busca" chama `fluxo_busca.executar` uma vez, com o
provedor configurado, e leva de volta ao passo 4 com o resumo/mensagem. Sem
`SERPAPI_API_KEY`/`TINYFISH_API_KEY` ele explica o que falta em vez de quebrar.
Nada é agendado e nenhuma mídia é baixada: só metadados.

### Pendências conhecidas

- Telas ainda no CSS antigo: home, busca na web, Valida, análise, domínios,
  execuções, perfil de busca, usuários, catálogo e formulários de criadora.
  Migrar uma por fase e só então remover `legado.css`.
- "Remoções" precisa de página e fluxo próprios.
- Cliente não tem histórico por criadora; por isso o item é oculto para ele.

## Fase 2 — Verificação de titularidade (27/11/2026)

### D17 — Sem verificação de titularidade nesta fase

Decisão: não implementar verificação, nem por código na bio nem por documento
manual. O cadastro de perfil segue livre: qualquer conta pode salvar qualquer
arroba em `perfil_monitorado`, e o perfil entra na pontuação e nas buscas na
hora, sem estado intermediário de "pendente".

Descartadas: código temporário na bio (`verif-XXXXX`, 48 h, conferência pela
bio pública com `instagram.buscar_perfil`, status verificado, auditoria e
bloqueio de escaneamento/remoção enquanto pendente) e documento verificado
manualmente.

Consequências aceitas:

- Sem status pendente não há o que bloquear, então o critério de aceite da fase
  (teste provando o bloqueio em todas as rotas de escaneamento e remoção) não
  se aplica: a fase não altera rotas.
- Continua possível cadastrar o perfil de outra pessoa. Se isso virar problema,
  a fase volta com o desenho do código na bio — a leitura da bio já existe em
  `app/core/instagram.py` e o caminho de gravação em `fluxo_busca`.
- Os perfis já cadastrados não foram apagados; nada muda para quem já configurou
  e não há migração de banco nesta fase.
- As plataformas fora do Instagram nunca tiveram consulta de bio. Como não há
  verificação, todas continuam iguais, sem tratamento especial.

## Fase 3 — Escaneamento agendado (27/11/2026)

### D18 — Fila em worker separado com RQ + Redis

A fase pedia para escolher entre tarefa no processo, worker separado e cron no
container. Ficou o worker separado: `web` só enfileira, `worker` executa e
`scheduler` dispara os horários vencidos. O limite global de 30/min precisa ser
compartilhado entre processos — um contador em memória não serviria — e o Redis
que a fila exige é o mesmo lugar onde a janela deslizante vive. RQ em vez de
Celery: o job é uma função Python simples, sem broker extra além do Redis, sem
beat e sem configuração de tarefas.

### D19 — Reserva no banco em vez de trava distribuída

Dois cuidados substituem um lock de fila: o scheduler avança `proxima_em` com
`UPDATE ... WHERE proxima_em = <valor lido>` (só um chamador ganha a linha) e o
worker troca `na_fila` por `rodando` com outro `UPDATE` condicional. Reiniciar
o container, reentregar um job ou subir dois workers não duplica execução; o
pior caso é uma execução pulada, que aparece no histórico.

### D20 — Limite global no Redis, com janela deslizante

`TINYFISH_REQUISICOES_POR_MINUTO` (padrão 30) vale para todas as criadoras
juntas. A janela é deslizante (30 em qualquer intervalo de 60 s, não 30 por
minuto de relógio) e o script Lua no Redis faz remoção, contagem e inserção
atomicamente. Sem Redis, o limitador cai para uma janela em memória — correta
em um processo só — e a fila também não funciona, então não há execução
silenciosa fora do limite.

### D21 — Limite diário por criadora

`BUSCAS_POR_DIA_LIMITE` (ambiente) → `app_settings.buscas_por_dia_limite` →
padrão 4. Conta qualquer tentativa do dia local (Brasília), inclusive falha:
sem isso um erro repetido a cada clique consumiria créditos sem limite. O botão
Escanear agora e o scheduler passam pela mesma checagem.

### D22 — Estados e motivos de falha

`busca_execucao` ganhou `origem`, `agendamento_id`, `iniciada_em`, `duracao_ms`
e `motivo_falha`. O status interno `erro` é exibido como "Falhou" (o valor
antigo foi mantido para não reescrever histórico), e `avisos` cobre execução que
terminou com erro parcial ou Instagram indisponível. Motivos: `sem_creditos`
(402), `limite_provedor` (429), `instagram_bloqueado`, `configuracao`,
`interrompida` e `fila`. Nada de mensagem crua do provedor como único registro.

### D23 — Fuso e padrão

O horário escolhido é o de `America/Sao_Paulo`; o banco guarda UTC. O padrão é
semanal (segunda-feira, 09:00), como pedido. A próxima execução é recalculada a
partir do horário reservado, não do momento do enqueue, para não acumular atraso
quando o scheduler fica parado.

### D24 — Perfis que entram na busca

A fase pedia "só perfis verificados", mas a Fase 2 foi fechada sem verificação
(D17). Entram os perfis com status **ativo**; pausado não entra. Não existe
coluna de verificação e nada foi inventado para simular uma.

### D25 — Histórico e contagem para o painel

`/configuracoes/historico` lista só as execuções da própria criadora (data,
status, provedor, nº de buscas, novos, duração e erro). A contagem de novos da
última execução aparece no card de perfis e no perfil de busca. A tela admin
`/execucoes` continua sendo o histórico por consulta, sem mudança.

## Fase 4 — Painel e fila de revisão (27/11/2026)

### D26 — Mapeamento das ações para os status existentes

As três ações da fila usam (quase) os status que já existiam em
`search_candidates`:

| Ação na tela | Status | Efeito |
| --- | --- | --- |
| **É meu** | `leaked` | entra em `leak_reports` como "no ar"; soma `n_confirmados` do domínio |
| **Não é** | `not_me` | sai da fila; soma `n_falsos` do domínio |
| **Não sei** | `unsure` (novo) | sai da fila de novos sem confirmar; não mexe nos contadores |

`pending` continua sendo "novos", e `official` continua válido no banco (revisão
antiga, conta como falso positivo); ele não aparece mais como botão na fila.

O desfazer volta cada id ao status anterior, subtrai o feedback somado
(`ajustar_feedback_dominio`, sem deixar contador negativo) e apaga o relato de
vazamento que a própria ação criou — relatos que já existiam ficam.

### D27 — Um card por `chave_grupo`, paginação por grupo

A fila agrupa em Python (o mesmo álbum em sites diferentes vira um card com os
outros links dentro) e pagina **grupos**, não linhas: 10 cards por página. Por
isso a consulta traz até 2000 linhas filtradas e o corte acontece depois do
agrupamento; é o suficiente para o volume atual e evita página com card
quebrado no meio. A ordenação padrão é por nota; "mais recentes" usa
`ultima_vez_em`.

### D28 — Filtros e "abaixo do corte"

Filtros: provedor (`engine`), site (`dominio`), nota mínima, data (7/30/90 dias)
e ordem. A aba "Novos" aplica o limiar de revisão; `?abaixo=1` mostra só o que
ficou abaixo dele, preservando o comportamento antigo da Valida. O link
"abaixo do corte" aparece sempre que existir item escondido.

### D29 — Ações sem recarregar, com desfazer de 8 segundos

O formulário funciona sem JavaScript (POST + redirect). Com JavaScript, o POST
vai por `fetch` e o card sai da lista sem recarregar; uma barra de "Desfazer"
aparece por 8 segundos e, se usada, reverte status, contadores e relato. O botão
que submeteu vai no `FormData` explicitamente — `new FormData(form)` sozinho não
inclui o `status` do botão.

### D30 — Ignorar domínio depois de três "Não é"

Ao marcar "Não é", o servidor conta os `not_me` daquele domínio para a criadora.
A partir de 3, a resposta sugere ignorar o domínio; a tela mostra o aviso com
"Ignorar domínio" (grava em `dominio_ignorado`) e "Agora não". A decisão é
sempre da criadora; nada é ignorado sozinho.

### D158 — Todo domínio visto aparece; omitir é escolha do operador

A lista `/admin/dominios` mostra todos os domínios que vieram nas buscas,
inclusive YouTube, Apple Music, Spotify, resultados oficiais, descartados e
os antigos "ignorados". O seed e `IGNORADOS_PADRAO` não omitem mais nada
sozinhos (o boot limpa essas omissões antigas); plataformas comuns só não viram
sugestão automática. O operador marca "Omitir da busca" (grava em
`dominio_ignorado`) ou "Voltar a mostrar na busca" (remove de lá). O domínio
omitido continua listado com o selo "omitido da busca", e a busca deixa de
salvar resultados dele (`resumo["omitidos"]`).

### D31 — Link externo e conteúdo adulto

Nenhum título é link direto. Abrir o site exige abrir o `<details>` "Abrir site
(pode conter conteúdo adulto)", que explica que o destino é externo e não
verificado, e só então mostra o link com `target="_blank"` e
`rel="noopener noreferrer nofollow"`. Os links do mesmo álbum seguem a mesma
regra.

### D32 — Painel, remoções e privacidade

`/` para cliente virou painel (contadores, última/próxima varredura e botão
"Revisar N novos"); admin continua na home operacional. "No ar", "em remoção" e
"removidos" vêm de uma coluna nova `leak_reports.situacao` (padrão `no_ar`); o
card de "No ar" permite avançar a situação, sem página própria de remoções
ainda. Toda consulta da fila usa o id da sessão (admin pode escolher a
criadora); POST com id de outra conta responde 404, e há teste para os dois
caminhos.

### D33 — O que saiu da Valida

`/valida` virou redirect 307 para `/revisao` e o template antigo foi removido.
A ordenação por semelhança de imagem que existia só nessa tela não foi levada
para a fila nova: a comparação por pHash continua no cálculo de pontuação e na
tela de análise; a fila prioriza nota, data e agrupamento. O histórico por
consulta em `/execucoes` não mudou.

## Fase 5 — Kit de remoção e acompanhamento (27/11/2026)

### D34 — Contato é dado do admin, nunca inventado

`contato_abuso_dominio` (dominio, url_formulario, email, observacao) é
preenchida à mão em **Operação > Contatos**. O código não preenche nem sugere
e-mail ou URL de formulário. Sem contato cadastrado, a criadora vê "cadastre o
contato deste site" e o texto continua copiável; quando o admin cadastra, o
contato aparece na hora seguinte, sem migração.

### D35 — Modelos em arquivos editáveis, sem base legal nossa

Os textos ficam em `app/modelos_remocao/pt.txt` e `en.txt`, com marcadores
`{{nome}}`, `{{arroba}}`, `{{urls}}`, `{{descricao}}` e `{{data}}`. Dá para
editar o arquivo sem mexer em código. A interface marca os dois como
"Modelo a ser revisado por advogado" e o texto é genérico: pede a remoção,
oferece confirmar a titularidade e pede resposta por e-mail. Nenhum artigo,
lei ou prazo jurídico é citado pelo app — esses trechos são preenchidos pela
criadora ou pelo advogado dela.

### D36 — Status do pedido e reflexo no painel

`pedido_remocao.status` usa `a_enviar`, `enviado`, `aguardando`, `removido` e
`recusado`. Cada mudança grava uma linha em `pedido_remocao_evento` (status,
nota, data), que é o histórico mostrado na tela. O mesmo evento atualiza
`leak_reports.situacao` dos links do pedido: `a_enviar`/`enviado`/`aguardando`
→ `em_remocao`, `removido` → `removido`, `recusado` → `no_ar`. O texto gerado é
salvo como snapshot no pedido e pode ser editado antes ou depois de enviar.

### D37 — Um pedido, vários links do mesmo site

O pedido tem domínio único e uma lista de itens (`pedido_remocao_item`). Na
criação, a tela lista todos os links confirmados daquele domínio e deixa
marcar mais de um; só os marcados entram no texto e no pedido. Links de outra
criadora nem aparecem: a consulta é sempre pelo id da sessão (admin escolhe a
criadora) e um id de outra conta responde 404, com teste.

### D38 — Checagem depois de N dias, sem abrir a página

Enviar um pedido agenda `proxima_checagem_em` para hoje + N dias. O N vem de
`REMOCAO_DIAS_CHECAGEM`, depois de `app_settings.remocao_dias_checagem`
(editável em **Contatos**) e, por fim, 7 dias. "Checar agora" roda uma busca
pelo link no provedor do vazamento (uma consulta por link, no máximo 5),
compara a URL normalizada e grava `checagem_resultado`/`checagem_json` mais um
evento. Se a URL não aparecer, o pedido ganha `sugestao_removido = 1` e a tela
pergunta se quer marcar como removido — nada muda sozinho. A checagem nunca
abre a página do site, só consulta o buscador; abrir link externo continua
exigindo o `<details>` com o aviso de conteúdo adulto.

### D39 — Atalho do Google (URL conferida em 27/11/2026)

O atalho aponta para `https://support.google.com/websearch/contact/content_removal_form?hl=pt-BR`,
o formulário oficial de remoção de conteúdo pessoal da Pesquisa Google
(confirmado na Central de Ajuda do Google em 27/11/2026). Ele é apresentado
como caminho separado do pedido ao site e não substitui um ao outro; o link só
abre dentro do aviso de site externo.

## Fase 6 — Avisos e histórico (27/11/2026)

### D40 — E-mail primeiro, com três interruptores

As preferências ficam em **Configurações > Perfis** (bloco "Avisos por
e-mail"): avisar a cada varredura com novidade, resumo diário e resumo
semanal, cada um ligado ou desligado de forma independente. O canal é só
e-mail nesta fase; outros canais entram depois, e a tela diz isso. O destino é
sempre o e-mail da conta, e só e-mails confirmados recebem.

### D41 — O e-mail não leva conteúdo sensível

O corpo tem a contagem de novos, o **domínio e o título** dos três de maior
nota e o link da fila. Não vai trecho, miniatura, URL do site nem imagem. O
link é `.../revisao`, sem parâmetro nenhum: exige login e não expõe dados na
URL. Há teste que falha se o trecho aparecer no texto ou no HTML e que exige
que o link não tenha `?`.

### D42 — SMTP como transporte neutro

O envio usa `smtplib` com `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`,
`SMTP_PASSWORD`, `SMTP_FROM` e `SMTP_TLS`. Serve para Resend, Postmark,
Mailgun, SendGrid, Amazon SES ou servidor próprio — muda só a credencial. Os
avisos entram numa caixa de saída (`aviso_email`) com chave única por varredura
ou período, então reentrega não duplica. Sem SMTP configurado, o aviso fica na
fila (nada é perdido) e a tela avisa; falha de envio fica registrada no
histórico do aviso. O worker chama o aviso logo depois de fechar a execução;
falha de e-mail não derruba a busca.

**Configuração de Brevo (serviço escolhido em 27/11/2026):**

| Variável | Valor |
| --- | --- |
| `SMTP_HOST` | `smtp-relay.brevo.com` |
| `SMTP_PORT` | `587` (STARTTLS) ou `465` (SSL; o app detecta e usa SSL) |
| `SMTP_USER` | o login SMTP do painel Brevo (e-mail da conta ou `[ID]@smtp-brevo.com`) |
| `SMTP_PASSWORD` | a **chave SMTP** (não a API key) |
| `SMTP_FROM` | um remetente verificado em Senders & IPs |
| `SMTP_TLS` | `1` (padrão; ignorado quando a porta é 465) |

O compose já expõe essas variáveis (inclusive `SMTP_USE_SSL`, aceito como
sinônimo de `SMTP_SSL`) e `SMTP_FROM`.

O plano gratuito do Brevo permite 300 e-mails por dia, o que cobre avisos
deste volume. Nenhuma credencial fica no repositório: tudo por variável de
ambiente.

### D43 — Resumos sem repetição

O scheduler, a cada ciclo, monta resumos devidos: diário uma vez por dia e
semanal a cada 7 dias, sempre a partir do último resumo registrado. Só cria
aviso quando há candidato novo acima do limiar no período. `python -m
app.core.avisos` também processa resumos e envia a fila, para rodar à mão.

### D44 — Linha do tempo por link e por perfil

Por link: detectado (primeira vez), revisado (data em que o status mudou —
coluna nova `search_candidates.reviewed_at`), enviado e removido (eventos do
pedido). Por perfil: plataforma, arroba, desde quando é monitorado e situação.
A busca usa todos os perfis ativos juntos e não guarda qual perfil achou cada
link, então os totais de links são da conta e a tela diz isso; nada é
atribuído a um perfil por chute. Revisões antigas, sem `reviewed_at`, aparecem
com "—".

### D45 — Como os indicadores são calculados

Sites reincidentes: domínios com 2 ou mais links confirmados. Tempo médio até
a remoção: média de (removido_em − pedido criado_em) dos pedidos removidos,
em dias. Taxa de remoção: links removidos ÷ links confirmados (não usa a fila
inteira, que inclui candidato não revisado). Sem confirmados, a taxa é 0% e o
tempo médio aparece como "—".

### D46 — CSV e PDF só com metadados

As duas exportações saem da mesma lista da linha do tempo e levam domínio,
URL, título, status de revisão, situação, datas e pedido — nunca trecho,
miniatura ou imagem. O CSV usa `;` e BOM para abrir no Excel em português. O
PDF é gerado em Python puro (`app/core/pdf_simples.py`), sem dependência nova,
com Helvetica e quebra de página; `file` reconhece o resultado como PDF 1.4.

## Fase 7 — Admin e operação (27/11/2026)

### D47 — Só existe o papel admin; não há revisor separado

As contas têm `role` `admin` ou `cliente`. Não foi criado um papel
"revisor" porque ninguém exerce essa função hoje: um revisor sem as demais
permissões só aumentaria a superfície de erro. Toda rota de operação usa
`exigir_admin`, e o teste de aceite abre `/admin`, `/admin/uso`,
`/admin/planos`, `/admin/modelos`, `/admin/auditoria`, `/dominios`,
`/contatos-abuso` e `/usuarios` como visitante (redireciona ao login) e como
cliente (403).

### D48 — Painel admin e modelos de texto no banco

`/admin` reúne o resumo, os atalhos para as telas que já existiam (domínios,
contatos, usuários), os sinais de abuso e as últimas ações. Os modelos de
remoção continuam tendo arquivo padrão em `app/modelos_remocao/`, mas agora
podem ser editados em `/admin/modelos`; o texto salvo em `modelo_texto` tem
precedência e "restaurar padrão" apaga a linha e volta ao arquivo. A tela
relembra que o modelo precisa de revisão do advogado.

### D49 — Uso e custo medidos, sem valor inventado

`/admin/uso` mostra buscas por criadora e por dia, o total diário, falhas por
`motivo_falha` (sem créditos, limite do provedor, Instagram bloqueado,
configuração, erro) e o uso do limite global de 30/min. O limitador grava a
contagem por minuto no Redis (ou na janela em memória quando não há Redis) e
só então exibe pico e total da última hora; nenhum preço de provedor é
inventado — o custo aparece quando a fatura for cadastrada.

### D50 — Limites por plano em tabela, aplicados de verdade

`plano_limite` guarda perfis monitorados, buscas por dia e frequência mínima
por plano; `users.plano` diz o plano da conta. A tabela já nasce com
**Gratuito** (5 perfis, 4 buscas/dia, 24 h) e **Pro (futuro)** (20, 12, 6 h),
este sem cobrança. O admin edita os valores e troca o plano da conta. Perfis
e buscas diárias usam o plano como fonte (ambiente continua com precedência
para testes/operação); a frequência fica registrada para quando a cobrança
existir, sem inventar bloqueio de agenda agora.

### D51 — Sinais de abuso: só alerta, nunca bloqueio automático

`/admin` lista sinais objetivos das últimas 24 h/7 dias: 5+ falhas de login
para o mesmo usuário, 3+ buscas com erro para a mesma criadora, 3+
verificações de remoção com erro, perfis
criados e removidos em sequência, volume acima do dobro do limite diário e
3+ exclusões de conta em 24 h. Nenhum sinal altera status, apaga dado ou
impede login; a decisão é humana. O teste confirma que a conta citada no
alerta continua entrando.

### D52 — Exclusão da conta: apaga os dados, anonimiza a auditoria

A tela **Minha conta** (`/configuracoes/conta`) mostra exatamente o que será
apagado (candidatos, perfis, variações, execuções, pedidos e fotos) e exige
senha + a palavra `EXCLUIR` (maiúsculas, exata). A exclusão usa os
`ON DELETE CASCADE` para os dados da conta, revoga as sessões e remove os
arquivos de mídia. Antes de apagar, grava `conta_excluida`; depois a trilha
fica com `actor_user_id` nulo e sem nome/e-mail. **Retenção escolhida pela
titular em 27/11/2026: 12 meses** (`RETENCAO_AUDITORIA_DIAS=365`), com purga
automática; a tela e o README dizem isso. O teste comprova que as tabelas da
conta ficam vazias, a sessão antiga não autentica e o evento de exclusão
permanece anônimo. Backups do provedor seguem o prazo de rotação contratado
fora do app; a exclusão não promete apagar cópias de backup.

### D53 — Auditoria e revisão de segurança

Eventos sensíveis vão para `auditoria_evento`: verificação de remoção,
exportação CSV/PDF, exclusão (auto ou pelo admin), aprovação/rejeição de
domínio, contato de abuso, modelo de texto, plano e criação/remoção de perfil.
A trilha guarda ator, ação, alvo, detalhe curto, IP e data — nunca senha,
token ou trecho de site.

### D54 — SerpApi só com busca por texto

A SerpApi deixou de usar as engines de imagem (`google_images`,
`google_images_light`, `google_lens` e `google_images_related_content`). O
endpoint agora é a Google Search API (`engine=google`), que devolve
`organic_results`: título, link, trecho e miniatura quando existir. Saíram o
upload de foto para o Lens, a escolha de foto salva na busca e o seletor de
conteúdo relacionado; a comparação por pHash continua para as miniaturas que o
resultado trouxer. `normalizar_resultados` aceita apenas a engine `google`, e a
tela mostra o endpoint como texto fixo, sem select. A busca por imagem do
catálogo (Google Cloud Vision) é outro caminho e não mudou.

Revisão de segurança aplicada: Argon2 para senha e mínimo de 12 caracteres;
sessões de 14 dias guardadas só como SHA-256 do token, com revogação no
logout, troca de senha/e-mail; cookie `HttpOnly`, `SameSite=Lax` e `Secure`
quando `COOKIE_SECURE=1`; bloqueio de login após 5 falhas em 15 minutos por
usuário ou IP (IP da conexão, não `X-Forwarded-For`); cabeçalhos CSP,
`X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy`, `Permissions-Policy`,
COOP e HSTS com cookie seguro; `Cache-Control: no-store` nas páginas HTML
autenticadas. Segredos ficam só em variáveis de ambiente — `.env` está no
`.gitignore`, `.env.example` não tem valores e nenhuma chave foi encontrada
em arquivo versionado.

### D55 — Navegação inferior separada por papel

A barra fixa do celular ficou só com o que o cliente usa no dia a dia:
**Revisão**, **Remoções**, **Configurações** e o menu **Mais** (Busca na web,
Minha conta e Sair). Tudo que exige admin — Painel admin, Histórico, Usuários,
Domínios, Contatos, Análise e Limites — saiu da barra e passou para o menu
**Admin**, no mesmo formato do "Mais" (`<details>` nativo, sem JS), visível
apenas para admin. O **Painel** (`/`) saiu da navegação nos dois tamanhos: é a
landing page e o logo no topo já leva para lá. O histórico de execuções deixou
de ser item principal e ficou no menu Admin. A lateral do desktop mostra as
mesmas listas, com a seção "Administração" só para admin.

### D56 — Barra inferior como fluxo e menus no topo

A barra fixa do celular passou a ser o fluxo de uso, na ordem em que a conta
percorre as telas: **Meus dados** (`/configuracoes/perfis`, o que foi dito no
onboarding: perfis, variações, páginas oficiais, agenda e avisos), **Revisão**,
**Remoções** e **Configurações** (`/perfil-busca`). São quatro alvos fixos, sem
menus escondidos dentro da barra.

Os menus **Mais** (Busca na web, Minha conta e Sair) e **Admin** (Painel admin,
Histórico, Usuários, Domínios, Contatos, Análise e Limites) subiram para o
cabeçalho do celular, à direita do logo, no mesmo `<details>` nativo e sem JS,
agora abrindo para baixo. "Meus dados" também marca `aria-current` ao abrir
`/onboarding`, já que ali ficam as mesmas informações. A lateral do desktop
continua mostrando as listas completas, com a seção "Administração" só para
admin.

O texto do logo "Monitoramento" fica oculto abaixo de `sm` para os dois botões
caberem na mesma linha em telas pequenas.

### D57 — /dominios lista o que as buscas viram, não só o que passou do limiar

A tela `/dominios` abria em "Sugeridos", que só recebia domínios com nota ≥ 50
e 2 execuções/criadoras; todo o resto que aparecia na Revisão não existia na
página. Agora `dominio_suspeito` aceita o status `observado`: toda aparição em
uma execução é registrada (mesmo sem sinal forte) e cria/atualiza o domínio
como `observado`. Quando ele atinge o limiar e as contagens mínimas, é
promovido a `sugerido`; a decisão humana (`aprovado`/`rejeitado`) nunca é
rebaixada nem sobrescrita. A tela abre na aba **Vistos nas buscas** e permite
aprovar/rejeitar também os observados.

Para o histórico anterior não ficar de fora, `reconstruir_dominios_vistos()`
refaz `dominio_execucao` e a lista a partir de `search_candidates` no boot
(idempotente, sem tocar em aprovado/rejeitado). Só domínio `aprovado` continua
somando na pontuação e nas consultas M2.

### D58 — Toda plataforma pede confirmação da conta ao ser salva

A confirmação em modal existia só no cadastro de criadora pelo admin
(`/usuarios`), e apenas para Instagram. No onboarding e em **Meus dados** o
arroba era gravado direto, sem chance de perceber um @ errado.

Agora o envio de `/onboarding/perfis` é interceptado: cada linha preenchida
consulta `POST /onboarding/perfis/verificar` e abre o modal "Essa é a sua
conta?" com foto, nome, @, bio e link. "Sim" marca a linha e segue para a
próxima; "Não" limpa e devolve o foco ao campo. O aviso "Conta confirmada"
some se a plataforma ou o arroba mudar. A gravação em si não mudou.

`app/core/perfil_publico.py` concentra as fontes: SerpApi (Instagram), oEmbed
(TikTok), API pública do AT Protocol (Bluesky) e Open Graph (X, YouTube,
Snapchat, Telegram, Linktree, Twitch, Kick). Facebook, OnlyFans, Privacy,
Fansly e Threads não expõem o perfil sem login/chave, então o modal mostra só
o que foi digitado e avisa. Qualquer falha de consulta vira confirmação manual
em vez de bloquear o cadastro; sem JS o formulário envia como antes.

### D59 — Conta criada pelo admin entra no onboarding no primeiro acesso

O formulário `/usuarios/novo` continuava pedindo o @ do Instagram (com a
verificação antiga, só para Instagram) e a conta criada caía direto no painel,
sem passar pelo onboarding que o cadastro público abre.

Agora o admin informa apenas usuário, e-mail, nome público e senha inicial; o
@ e os demais perfis são pedidos no onboarding. Ao criar a conta, a chave
`onboarding_pendente:<id>` é gravada e o primeiro login de um cliente com essa
chave redireciona para `/onboarding` (o marcador é consumido no mesmo acesso).
O onboarding continua retomável e “Configurar depois” segue valendo, igual ao
cadastro público.

### D60 — Páginas oficiais têm uma tabela só

Havia duas listas para a mesma ideia: `sites_oficiais` (catálogo antigo do
admin, ligado a `criadoras`) e `pagina_oficial` (a lista lida pela pontuação,
pelo onboarding e pelas configurações da criadora). A tela de edição do admin
mostrava a primeira e o resto do sistema usava a segunda.

Agora `pagina_oficial` é a única fonte. No boot, `iniciar_banco` copia as
linhas de `sites_oficiais` que têm conta (`criadoras.user_id`) para
`pagina_oficial` com `origem = 'catalogo'` e descarta a tabela antiga. O
catálogo do admin edita a mesma lista da criadora, pelas rotas
`/paginas-oficiais`; o `nome` do site deixou de existir, porque a página é
identificada pela URL (o domínio fica guardado para exibição).
`scripts/migrar_sqlite_para_postgres.py` faz a mesma fusão ao copiar um banco
SQLite antigo.

## Fase 5B — Cadeia do domínio (30/11/2026)

### D61 — Só DNS e RDAP; o site do link nunca é acessado

Para saber quem pode agir sobre um link, o app resolve A/AAAA e NS (dnspython) e
consulta RDAP pelo bootstrap oficial da IANA (`data.iana.org/rdap/dns.json`,
`ipv4.json`, `ipv6.json`). Nenhuma requisição HTTP vai ao site infrator: sem
página, sem download, sem imagem. Timeout curto e falha tratada; o que falha
entra em `cadeia_dominio.erro` e a tela Remover abre do mesmo jeito.

### D62 — Regras de CDN em arquivo, com fonte oficial

A detecção não está no código: `app/core/cdn_regras.yaml` guarda, por provedor,
os sufixos de nameserver e as faixas de IP publicadas, mais a URL da
documentação oficial conferida. Começa com Cloudflare (`<nome>.ns.cloudflare.com`,
Foundation DNS e a lista de `cloudflare.com/ips-v4|ips-v6`, conferidas em
30/11/2026). O YAML traz uma cópia das faixas para funcionar sem rede; o botão
**Atualizar** relê as URLs oficiais e, se elas falharem, mantém a cópia.
Acrescentar outra CDN é acrescentar um bloco, sem tocar em Python.

### D63 — Cache de 7 dias, histórico só quando muda

`cadeia_dominio` guarda a última consulta e `expira_em` (padrão 7 dias, por
`CADEIA_DIAS_CACHE` ou `app_settings.cadeia_dias_cache`). Dentro do prazo a tela
lê o banco, sem rede; **Atualizar** força a consulta. Falha sem nenhum dado é
reconsultada em 1 hora para não martelar RDAP. `cadeia_historico` só ganha linha
quando CDN, hospedagem, registrador ou IPs mudam — é o registro do "salto de
domínio" (troca de hospedagem/CDN). Onde há CDN, a hospedagem fica
"desconhecida; a CDN encaminha o aviso e informa a hospedagem" e o RDAP do IP
nem é consultado.

### D64 — Contato com origem visível e prioridade do manual

Cada camada (Site → CDN → Hospedagem → Registrador) mostra nome, contato,
origem e se é verificado. `contato_abuso_dominio` (manual) tem prioridade sobre
o RDAP; quando os dois divergem, os dois aparecem. O que veio do RDAP é marcado
como **não verificado**; nada é inventado e camada sem contato mostra "cadastre
o contato". Só entram nome de organização, nome de registrador/hospedagem e
e-mail de abuso. `rdap_bruto` guarda a resposta crua **saneada**: entidade
`registrant` de pessoa física é descartada e a de organização fica só com
`kind` e `fn`, então nome e e-mail do titular não são persistidos (há teste que
falha se aparecerem). O campo manual `host_informado_pela_cdn`
(texto + data) passa a valer como hospedagem, com origem "informado pela CDN".

### D65 — Texto por camada reaproveita o modelo da Fase 5

"Gerar texto para esta camada" usa o mesmo `gerar_texto` da Fase 5 e insere uma
linha `Enviado para: <camada> — <contato>` logo depois do assunto. Nenhum
trecho jurídico é acrescentado; a tela pede revisão antes do envio e o aviso de
modelo a ser revisado por advogado continua. Nada é enviado pelo app.

### D66 — Limite de RDAP por minuto

`CADEIA_RDAP_POR_MINUTO` (padrão 20, também por
`app_settings.cadeia_rdap_por_minuto`) usa janela deslizante em memória. Sem
vaga, a consulta daquela rodada é pulada com aviso na tela em vez de segurar a
requisição; a próxima abertura tenta de novo.

## Fase 5C — Escada de escalonamento (30/11/2026)

### D67 — O app não envia nada; ele prepara e lembra

Cada degrau tem destino, prazo e texto pronto, mas o envio é sempre da criadora.
Não há SMTP, automação de formulário nem requisição ao site: a única consulta
externa da escada é a mesma busca da Fase 5. Automatizar o envio fica para uma
fase própria, se pedida.

### D68 — Degraus e prazos em YAML, ancorados na criação do pedido

`app/core/escada_regras.yaml` define os grupos (dia 0: site, hospedagem, Google,
Bing; dia 4: reenvio à hospedagem e DMCA; dia 8: registrador, índices e
Telegram) com `dia`, `prazo_dias`, `condicao` e `destino`. O dia 0 é a data de
criação do pedido, contada em dias inteiros no fuso `America/Sao_Paulo` e
gravada como `AAAA-MM-DD`. Ajustar os números no arquivo muda cálculo, tela e
rotina sem tocar em Python (há teste que reescreve o YAML e confere as datas).
Condições: `hospedagem_conhecida` (RDAP/5B) e `link_telegram` (algum item é
`t.me`); `manual` só entra pela mão da criadora.

### D69 — Status da Fase 5 + dois novos, e transições fechadas

`a_enviar`, `enviado`, `aguardando`, `removido` e `recusado` são os mesmos da
Fase 5; a fase acrescenta `sem_resposta` (a criadora registra o silêncio sem
marcar removido) e `nao_aplicavel` (camada que não existe para aquele link).
`pedido_remocao.status` continua sendo o guarda-chuva do pedido. As transições
válidas estão em `escada.TRANSICOES` e são validadas no banco: por exemplo,
`a_enviar` não vai direto para `removido`; `removido` é terminal; `enviado` e
`aguardando` podem voltar um ao outro (reenvio). Cada mudança grava
`acao_remocao_evento` e auditoria.

### D70 — Presença só pela busca, e "removido" é sugestão

A rotina diária (`scheduler.executar_ciclo`, protegida por
`reservar_rotina_diaria`) confere no máximo `checagens_por_dia` URLs ativas por
dia, uma execução por dia, e grava `checagem_resultado` (`presente`, `ausente`
ou `erro`) na ação. Se a busca não encontra o link, a ação ganha
`sugestao_removido` e a tela pede a confirmação — o status não muda sozinho,
nem por ausência na busca. O botão **Ainda está no ar / Já saiu** grava a
mesma checagem com a palavra da criadora. Nada abre a página do site.

### D71 — Um grupo de degraus por vez, sem duplicar tarefa

`garantir_degras` cria apenas o menor grupo vencido que ainda não existe e
`UNIQUE (pedido_id, degrau, url)` impede repetição em reaberturas e em
execuções concorrentes; `escalar_vencidas` também só cria o próximo grupo, então
o vencimento de um prazo gera uma única tarefa. De propósito, nada é marcado
como "sem resposta" automaticamente: a escada mostra atraso e a criadora
decide.

### D72 — Modelos por camada e o caso do Telegram

`app/modelos_remocao/camadas/` tem um arquivo por camada (site, hospedagem, cdn,
registrador, google, bing, telegram, indice, dmca, rede_social), editável sem
deploy de código, sempre marcado na interface como **modelo a ser revisado por
advogado**; nenhuma base legal é citada. Antes de qualquer texto aparece o aviso
de que o pedido pode ser repassado e publicado em bancos públicos de avisos e
leva o nome da criadora. O modelo do Telegram vai para `dmca@telegram.org` com
o link `t.me` exato e avisa que grupos/conversas privadas ficam fora do processo
de copyright. Destinos oficiais (Google, Bing, Telegram) foram conferidos na
documentação em 30/11/2026 e ficam no YAML.

### D73 — Métricas e CSV só de metadados

`metricas()` agrega por camada e por domínio: enviadas, removidas, recusadas,
pendentes, tempo médio (envio → remoção) e taxa de aceitação; Google e Bing
aparecem separados, base para uma futura candidatura ao programa de parceiros.
`/remocao-metricas.csv` exporta apenas domínio, camada, degrau, status, canal,
datas e dias até a remoção — nunca URL, título, trecho ou destinatário.
Domínio com `limiar_dominio` ou mais links pendentes ganha a sugestão de ação no
nível do registrador, com o histórico do próprio domínio na tela.

### D74 — Declaração de titularidade antes de gerar o texto

Antes de gerar qualquer texto da escada, o degrau mostra o aviso de repasse e um
checkbox obrigatório: “Declaro que sou a titular ou representante autorizada e
que as informações deste pedido são verdadeiras…”. Ao aceitar, `acao_remocao`
grava `declaracao_em` e `declaracao_usuario` (data/hora e usuário, **sem IP**), o
texto é gerado na hora e um evento “Declaração de titularidade aceita” entra no
histórico do degrau. Sem o checkbox não há texto: o POST volta com erro e nada é
gravado. A opção por declarar **a cada texto gerado**, e não uma vez por conta,
mantém o rastro ao lado de cada aviso que leva o nome da criadora; o custo é um
clique por camada. O texto do pedido da Fase 5 não passa por esse checkbox
porque já existia desde a fase anterior.

### D75 — Reupload é comparação de metadados, não de mídia

`impressao_candidato` guarda só título normalizado, tokens, tipo de página,
nº de arquivos, tamanho, domínio e nome-base casado. O casamento usa `difflib`
(sem `pg_trgm` e sem dependência nova): mesmo título com mesmos arquivos em
outro domínio é **alta**; título diferente com mesmos arquivos e tamanho é
**média**; título só com palavras genéricas, curto demais ou sem o nome da
criadora não gera alerta. Nada abre a página, baixa arquivo ou compara
imagem/hash.

### D76 — Só candidato novo, sempre da mesma criadora

`detectar_reuploads` pega os candidatos cuja `primeira_vez_em` é da execução
corrente (não o flag `novo_para_criadora`, que duas consultas da mesma execução
podem apagar) e compara apenas com `status = 'leaked'` do mesmo `user_id`.
Criadoras diferentes nunca entram na mesma comparação. Um alerta por
`chave_grupo` e `UNIQUE (criadora_id, candidato_novo_id, candidato_origem_id)`
evitam duplicata quando a próxima busca vê o mesmo link.

### D77 — Vigilância pós-remoção sem abrir o site

Ao marcar uma `acao_remocao` como `removido`, nasce `vigilancia` (8 semanas,
consulta semanal, ajustável). Ela reconsulta os modelos M1/M2 do `consulta_log`
que acharam o item, grava cada tentativa em `vigilancia_consulta` e encerra ao
fim do prazo sem enfileirar mais nada. Provedor sem chave ou listado em
`REUPLOAD_PROVEDORES_SEM_COTA`/YAML é pulado com aviso e os demais continuam;
TinyFish continua passando pelo limite global de requisições por minuto.

### D78 — Reincidência entra no degrau do dia 4

O pedido criado por "É reupload" nasce com `degrau_inicial` configurado
(`hospedagem_reenvio`, dia 4). `calcular_prazos` esconde os degraus anteriores
do dia 0, então a escada não repete o que já foi feito no pedido original. A
ação nasce preenchida com anotação `reincidência`, sem texto: o texto continua
dependendo da declaração de titularidade da Fase 5C.

### D79 — Domínio reincidente é contado por ocasião

Cada confirmação soma `dominio_suspeito.n_reuploads` (global) e
`dominio_reincidencia.n_reuploads` (por criadora). `n_reincidencias` conta os
**dias distintos** com reupload confirmado dentro da janela
(`reincidencia.dias`, padrão 30); o selo **reincidente** aparece quando esse
número atinge `reincidencia.ocasioes` (padrão 3). O selo aparece na revisão, na
escada do pedido e na sugestão de ação do domínio.

### D80 — Aviso de reupload usa o canal existente

Nada de canal novo: `notificar_reuploads` usa `preferencia_aviso.email_scan` e a
mesma caixa `aviso_email`, com chave única por alerta. O texto leva só domínio,
título e a contagem — nunca trecho, miniatura ou URL do site. Sem SMTP
configurado o aviso fica na caixa, como nas outras fases.
### D81 — Representação com a criadora no comando

O papel `cliente` continua sendo a criadora (sem migração de dados) e nasce o
papel `operador`. `atribuicao` liga operador a criadora; o operador só alcança
as criadoras atribuídas e a criadora só vê o dela. Toda consulta e toda ação
filtram por `criadora_id` e, quando o ator é operador, pela atribuição.

### D82 — Contrato assinado fora do app

`autorizacao` guarda escopos, perfis, modos, versão, referência, data de
assinatura, método e o caminho do PDF na pasta privada (`CONTRATOS_DIR`, fora de
`/static`). Não há texto jurídico no repositório nem integração de assinatura
eletrônica nesta fase. O download do PDF exige a criadora, o operador atribuído
ou o admin, e cada download entra na auditoria.

### D83 — Aviso de ciência antes de ativar

A assinatura exige o checkbox de ciência: os avisos levam o nome da criadora e
podem ser repassados ao operador do site e a terceiros. O aceite fica em
`autorizacao_evento` e na auditoria. O escopo “envio em nome da empresa do
operador” mostra o aviso de anonimato antes de ser ligado.

### D84 — Escopos ligáveis e modos por escopo

Oito escopos, cada um com impacto baixo, médio ou alto. O padrão é
`automatico_no_escopo` para baixo, `aprovar_lote` para médio e
`aprovar_cada_item` para alto, guardado em `autorizacao.modos`. A criadora pode
trocar o modo de cada escopo, menos depois de revogar.

### D85 — Trava única de envio

`representacao.avaliar_envio` é a única porta: autorização ativa na vigência,
escopo que cobre a camada (`ESCOPO_DA_CAMADA`), ao menos um perfil ativo coberto
(e o perfil da ação, quando houver) e todas as URLs do pedido em `leak_reports`
(“é meu”). Qualquer falha devolve motivo e mensagem claros; o operador não
registra envio. A trava vale para o envio em nome da criadora; a própria
criadora continua podendo registrar o envio que ela fez.

### D86 — Aprovação de maior impacto é da criadora

Ações de maior impacto nascem `aprovacao_status = 'pendente'` e só saem disso
com a aprovação explícita da criadora em “Precisa de você” (ou quando o escopo
está em `automatico_no_escopo`). O operador vê o motivo e não pode aprovar por
ela.

### D87 — Suspender e revogar cancelam a fila

Suspender ou revogar grava status, motivo e data, marca as ações `a_enviar` com
aquela `autorizacao_id` como `nao_aplicavel`, mantém o histórico e cria
notificação para os operadores da criadora. Revogada não volta a ativa;
suspensa pode ser reativada.

### D88 — Pedido avulso não é autorização

O botão “Pedir ação” cria `pedido_acao` com origem, autor e data. O pedido não
amplia escopo nem substitui o contrato. A resposta do operador volta como outro
`pedido_acao` (origem `operador`) e aparece em “Precisa de você”.

### D89 — Conferência manual do operador e lembrete de perfis

O “código na bio” não existe neste projeto e não será criado. O perfil ganha
`conferido_em`, `conferido_por` e `conferido_como`, preenchidos pelo operador na
conferência manual. A criadora confirma os perfis a cada 30 dias (configurável);
sem confirmação o operador recebe aviso, nada é bloqueado.

### D90 — Auditoria append-only e retenção do contrato

`auditoria_evento` ganhou gatilhos que recusam UPDATE e DELETE. A única
alteração aceita é a anonimização do vínculo do ator na exclusão de conta (D52);
ação, data e alvo permanecem. `purgar_auditoria` passou a limpar só tentativas
de login. A retenção de 12 meses vale para o contrato: antes de apagar o PDF, o
app exporta os metadados para `CONTRATOS_DIR/exportacoes` e registra o evento.

### D91 — E-mail e PDF sempre no tema claro

Cliente de e-mail não lê `var()` nem a folha do produto, e papel é branco. As
mensagens em HTML e o PDF usam `app/core/paleta.py`, que lê `tema.css` e resolve
os tokens do tema claro em `#rrggbb`; o HTML também declara
`color-scheme: light`, para o cliente não inverter as cores. Nenhum hex é
escrito em `avisos.py` ou `pdf_simples.py` — quem muda um tom muda só o tokens.

### D92 — Impressão sempre no claro

Os blocos de tema escuro ficaram dentro de `@media screen`, então a impressão
— inclusive o "Salvar como PDF" do navegador — herda o `:root` claro sem repetir
paleta. `@media print` só fixa `color-scheme: light` e pinta `html`/`body` com
os tokens de fundo e texto. Na tela nada muda.

### D93 — `--warning-rgb` acompanha o tom do aviso

O aviso claro passou de `#d98a1f` para `#9a6208` para passar no contraste, mas a
tripla `--warning-rgb` continuava no tom antigo e deixava fundo e borda do badge
em outra cor. Agora é `154 98 8`, a mesma cor do `--warning`.

### D94 — Favicon e escudo em arquivo, gerados dos tokens

`scripts/gerar_marca.py` escreve `escudo-claro.svg`, `escudo-escuro.svg` e
`favicon.svg` a partir de `paleta.py`, então a marca não inventa cor: um tom
novo no `tema.css` chega nela ao rodar o script. O `<link rel="icon">` aponta
para a versão do tema carregado; no automático vale o arquivo único, que troca
de cor por `prefers-color-scheme`. Os três entram como exceção justificada em
`scripts/verificar_cores.py`, porque são artefatos.

### D95 — Nome do produto por `APP_NOME`

`app/core/produto.py` lê `APP_NOME` (padrão `Monitoramento`) e o valor chega aos
templates como `produto`: título, cabeçalho, rodapé da landing e avisos de saída
para sites externos. Trocar o nome é trocar a variável, sem tocar em template,
rota ou código.

### D96 — Domínio rejeitado volta a mostrar a decisão

Rejeitar tirava os controles do card em `/dominios`: um clique errado (ou um
site que mudou de dono) ficava sem conserto pela tela. O card `rejeitado` agora
mostra o formulário **Aprovar** com o tipo, igual a observado e sugerido, e o
botão **Rejeitar** some porque repetir a decisão não muda nada. O POST já
aceitava a transição; `hosts_para_consulta` e a pontuação releem o banco a cada
busca, então reverter a rejeição vale na hora, sem reiniciar.

### D97 — Teto diário do TinyFish dentro do app

O plano gratuito do TinyFish são 12.000 buscas por dia (UTC) e o app só
descobria o fim pelo HTTP 402. `limite_taxa.limite_por_dia()` lê
`TINYFISH_REQUISICOES_POR_DIA` (padrão 12000) e `reservar_dia_tinyfish()` conta
cada chamada num contador por dia no mesmo store do limite de 30/min (Redis
quando existe, memória senão). `tinyfish.pesquisar` reserva antes de pedir e
levanta `TinyFishLimiteDiario` ao passar do teto, com a hora do reset;
`/limites` mostra usadas, teto e quanto resta.

### D98 — Agendamento da busca é decisão do admin

A criadora decidia frequência, horário e disparo da própria busca, o que
contraria a operação: o ritmo de varredura é do serviço. A seção saiu de
`/configuracoes/perfis` (`partials/agendamento.html` foi removido) e as rotas
`/configuracoes/agendamento*` e `/configuracoes/escanear-agora` deram lugar a
`/admin/agendamentos`, que lista as contas `cliente` com o agendamento de cada
uma, salva, desliga e dispara com auditoria (`agendamento_alterado`). A criadora
continua vendo quando a próxima busca roda no painel e no histórico; ela só não
decide mais. No `/painel`, o atalho de Ajustes deixou de citar horário.

### D99 — Uma autorização por criadora, sem exigir PDF

Duas autorizações ao mesmo tempo deixavam dois contratos vigentes e duas listas
de escopo para a mesma ação. Agora `POST /autorizacao` recusa quando já existe
uma com status diferente de `revogada`, e a tela troca o formulário por um aviso
apontando "Suas autorizações"; revogar libera criar outra. A assinatura não
exige mais PDF anexado nem referência do contrato: basta o aceite de ciência, e
o PDF continua opcional no upload. O texto de retenção e exportação continua
valendo para quando o arquivo existir.

### D100 — "Provável vazamento" exige sinal de identidade

Domínio conhecido (+40) mais palavra suspeita (+30) chegava a 70 sem nada que
ligasse o resultado à criadora: qualquer página de um site de vazamento virava
"prova". Agora `pontuacao.avaliar` marca `sinal_identidade` quando encontra o @,
o nome público, uma variante do nome ou o nome-base no título de um host
aprovado (e, com a D102, quando a imagem dela aparece no resultado). Nota alta
sem esse sinal vira `indefinido` com motivo explícito, por mais que o domínio e
as palavras somem. A nota continua à vista da equipe: o que muda é o rótulo, não
o número.

### D101 — Reupload só compara com o que já foi removido e exige link no ar

A comparação usava todo candidato `leaked`, inclusive o que a criadora tinha
acabado de marcar como "É meu" e cuja remoção ninguém tinha pedido. O alerta
dizia "voltou a aparecer" para algo que nunca saiu. `listar_candidatos_origem`
agora exige uma `acao_remocao` com status `removido` para o mesmo link. Antes de
criar o alerta, `detectar_reuploads` faz uma checagem de resposta (HEAD, com GET
curto só quando o site recusa HEAD) na URL nova: 2xx/3xx, 401/403 ou 429 provam
que a página existe (recusar o nosso pedido não é sumir); 404/410 e falha de
rede não viram alerta. Continua sem baixar mídia e a checagem é limitada a 10
links por execução. A chave de debounce passou a ser `chave_grupo` ou, quando
não existe, nome-base + número de arquivos + tamanho: o mesmo álbum em dois links
gera um alerta, não dois.

### D102 — Busca por imagem (Google Lens) a partir das postagens do perfil

O elo de prova que faltava era a imagem: o título pode repetir o nome em
qualquer lugar, a foto não. A cada execução com SerpApi, `busca_imagem` pega as
miniaturas públicas das postagens do Instagram já salvas no banco (até
`BUSCA_IMAGEM_LIMITE`, padrão 2, 0 desliga) e consulta `engine=google_lens` com
`url`. Os achados entram no mesmo `consulta_log` como modelo **L1**, com
`origem_imagem` na pontuação: +35 e sinal de identidade, porque a imagem é dela.
Não é preciso upload novo — a criadora não envia nada. Falha ou cota da Lens é
registrada e a busca por texto segue. As miniaturas do Instagram são URLs
assinadas e podem expirar: quando a Lens recusa, o erro fica no log da execução.

### D103 — M1 e M2 por padrão, rendimento por modelo à vista

As consultas logadas mostravam M3 e M5 gastando cota sem devolver candidato,
enquanto M1 (@ com termo) e M2 (nome-base + host aprovado) traziam o que virava
candidato. `CONSULTAS_MODELOS` escolhe os modelos por execução; o padrão é
`M1,M2`. Os geradores de M3, M4 e M5 continuam no código e voltam com a variável
(`M1,M2,M3,M4,M5`), sem mudança de lógica. Para decidir com número,
`db.rendimento_por_modelo` soma consultas, resultados e candidatos das últimas
execuções e a página **Execuções** mostra a tabela — incluindo L1. O corte de
modelo passa a ser medido, não suposto.

### D104 — Tipo da fonte separa site, hospedagem, fórum e rede social

Os resultados de naturezas diferentes caíam na mesma fila. `app/core/tipo_fonte.py`
classifica só por texto (URL, título, trecho e o tipo que o operador cadastrou),
sem abrir nenhuma página: `site_vazamento`, `hospedagem_arquivos`, `forum`,
`rede_social`, `pagina_oficial` ou `outro`. A precedência é o tipo cadastrado do
domínio (correção do operador vence a regra), depois rede social conhecida,
depois padrão de URL de fórum. Rede social nunca soma o peso de "domínio de
vazamento" na nota (o motivo fica explícito) e domínio de uso misto soma menos.
Para redes sociais, o @ da URL é comparado com os perfis cadastrados e as
variações do nome: igual vira `official` (e sai da fila), parecido entra como
"perfil parecido" e sem relação fica fora da fila. O limite de semelhança é
`TIPO_FONTE_DISTANCIA_MAXIMA` (padrão 2, Levenshtein sobre o nome compacto).
As colunas novas vivem em `search_candidates` (migração sem apagar dados) e a
fila de perfis falsos em `perfil_falso`.

### D105 — Domínios de foco do operador entram primeiro na busca

O `dominio_suspeito` ganhou `foco`, `prioridade`, `uso_misto`,
`dominios_relacionados`, `ativo`, `redireciona_para` e `verificado_em`, e o tipo
`forum` entrou na lista. O console `/admin/dominios` permite buscar, filtrar,
editar, aplicar em lote e importar lista/CSV com relatório (domínio existente
nunca é sobrescrito; linha repetida só completa campo vazio). Domínio de foco
entra em toda execução como modelo **F** (`nome-base site:domínio`), logo depois
da consulta de identidade (M1) e antes de M2/M3/M5, com teto de 5 por execução
para não consumir a cota inteira; a tela mostra quantas consultas o foco consome
hoje. "Verificar agora" chama apenas
`app/core/coletor.py`; como o K0 ainda não existe, o coletor responde
`indisponivel` e nada é acessado. Quando o K0 chegar, redirecionamento vira
domínio `sugerido`, nunca aprovação automática. Toda mudança é auditada.

### D106 — Seed de domínios idempotente e com relatório

`app/core/dominios_seed.yaml` passou a trazer a lista do card K2 com tipo,
status, uso misto, foco e observação. `db.semear_dominios` devolve relatório
(`criados`, `mantidos`, `conflitos`) e nunca altera registro existente.
`carregar_seed` rebaixa para `sugerido` qualquer domínio de uso misto que venha
como `aprovado`. `scripts/seed_dominios.py` roda o seed e imprime o relatório;
não acessa nenhum domínio. `thothub` ficou sem sufixo porque o card manda não
inventar o endereço atual.

### D107 — Atividade em fóruns pelo plano B, só com números e datas

Como o coletor (K0) não existe, a leitura direta fica desligada e o K3 usa o
plano B do card: busca direcionada (título + domínio) nos provedores ativos,
pulando provedor sem chave/cota. `app/core/atividade.py` extrai apenas números
(respostas, visualizações, curtidas), data da última atividade e contagem de
padrões de pedido de link (PT/EN). `None` (sem dados) é diferente de zero.
Comparar duas leituras devolve `sem_dados`, `estavel` ou `crescendo`; acima dos
limites (`ATIVIDADE_LIMITE_CRESCIMENTO`, `ATIVIDADE_LIMITE_PEDIDOS`) o operador
recebe aviso. O banco guarda só contagens, datas e IDs — nunca texto, autor ou
HTML. Links confirmados em domínio `forum` viram persistentes sozinhos; a tela
`/admin/links-persistentes` mostra a evolução e abre o site em nova aba, com
aviso de conteúdo adulto.

### D108 — Cadastrar página/perfil durante a revisão

`app/core/pagina_minha.py` detecta só pelo formato se o endereço é perfil de
rede social ou página comum, valida `http(s)` e rejeita esquema perigoso e
espaços. O escopo "todo o site" só é aceito quando o domínio parece próprio:
rede social, hospedagem de arquivos, agregador/índice de vazamento e uso misto
são bloqueados com frase simples, para um cadastro não esconder vazamentos
futuros. Ao salvar, o cartão e todos os candidatos do mesmo `chave_grupo`/URL
viram `official`, e o cadastro pode ser desfeito; remover um cadastro reabre os
itens. Operador/admin pode cadastrar em nome da criadora, com auditoria
(`em_nome_de`). Nenhuma URL cadastrada é aberta e nenhuma mídia é baixada.

> Nota: o card #39 ("DECIDIDO — acessar sites de vazamento e fóruns
> diretamente") é um registro de decisão, não um pedido de desenvolvimento, e
> por isso não foi implementado aqui. O módulo coletor (K0) segue como card
> separado; K1 e K3 detectam a ausência dele e usam o caminho alternativo.

### D109 — Coletor seguro (K0): texto público, robots e dois backends

O dono decidiu que o sistema pode ler diretamente sites de vazamento e fóruns.
Toda saída HTTP para esses sites passa a viver em `app/core/coletor.py`; nenhuma
outra parte do código abre página de terceiro por conta própria. Decisões
confirmadas nesta rodada: (a) fóruns pelo **TinyFish Fetch**
(`api.fetch.tinyfish.ai`, que renderiza JavaScript e não expõe o IP do serviço) e
demais checagens pelo **servidor do Render**; (b) **robots.txt sempre
respeitado**; (c) **User-Agent de navegador comum** (a alternativa honesta
continua documentada no módulo).

O coletor só aceita http/https, resolve o DNS e recusa IP privado, loopback,
link-local, multicast, reservado e metadados de nuvem (inclusive
169.254.169.254) antes de cada salto; segue no máximo 3 redirecionamentos,
revalidando cada destino, e valida também o `final_url` devolvido pelo TinyFish.
Há timeout (10 s), teto de 2 MB, só HTML/texto e nenhum JavaScript no servidor.
O HTML bruto nunca é gravado: saem apenas título, texto extraído, IDs de posts e
um hash SHA-256.

Cortesia: uma leitura por domínio a cada 5 s, teto de 50 por execução, espera
crescente em 429/403 e disjuntor que pausa o domínio por 10 min após 3 falhas
seguidas. `robots.txt` fica em cache por 1 h; 404 libera, 401/403 e 5xx bloqueiam,
e falha de rede também bloqueia por precaução. Login, paywall e desafio anti-robô
viram `bloqueada` — nada é contornado.

Segurança: sinal de conteúdo envolvendo menores interrompe a leitura, não
guarda título, texto, hash nem a URL (o log fica só com o domínio), avisa os
operadores e mostra a orientação de denúncia (SaferNet Brasil; confirmar o canal
atual). A criadora não vê nada deste módulo: a auditoria `coleta_log` é do
operador e não tem conteúdo.

`verificar_dominio` confere DNS, HTTP, redirecionamento e título, grava
`ativo`, `redireciona_para` e `verificado_em` e sugere o destino como domínio
`sugerido` (nunca aprova sozinho). O console ganhou o interruptor
`COLETOR_ATIVO`, escolha de backend, lista de nunca acessar, limites e as últimas
leituras. A frase “Nunca abrimos o site do vazamento” saiu da página inicial e do
README; o texto novo explica que só o texto público é lido. **Texto provisório:
revisar com advogado antes de publicar.** Limitações conhecidas: a validação de
DNS não impede DNS rebinding entre a checagem e a conexão, e limites/disjuntor
são por processo. A leitura direta do K3 continua no plano B até o card próprio
ligá-la a este módulo.

### D110 — Consentimentos de imagem e de biometria separados do contrato

O V0 acrescenta à seção de Autorização dois consentimentos que ainda não têm
uso no produto: `imagem` (hash de imagens e de quadros de vídeo) e `biometria`
(modelo numérico do rosto). Eles viram escopos próprios na autorização
(`comparar_imagens`, impacto médio; `reconhecimento_facial`, impacto alto), mas
quem libera o uso é o registro em `consentimento_imagem`, com texto
versionado, método, referência do pedido e a confirmação de que as imagens são
dela. `app/core/consentimento.py` é a única porta (`exige_consentimento`);
`exigir_para_job` registra “sem consentimento” e a auditoria quando V1–V5
tentarem rodar sem ele.

O consentimento de biometria é uma caixa separada e destacada, com o texto
provisório marcado “PROVISÓRIO: revisar com advogado” — o texto final vem da
seção legal. Só se guarda número: `dado_derivado_imagem` recebe hash ou vetor,
nunca a foto, o quadro ou o rosto de terceiros. Revogar para o uso na hora,
cancela os jobs pendentes em `job_imagem`, apaga as referências e grava
`consentimento_apagamento` (quantidade e data, sem conteúdo). O prazo é
configurável por `CONSENTIMENTO_PRAZO_APAGAMENTO_HORAS` (padrão 0, imediato) e
a rotina diária cumpre o que ficou agendado. Suspender e reativar mantêm o
mesmo registro; revogar exige um consentimento novo.

O operador atribuído registra a pedido da criadora no console, com a
referência do pedido, e a auditoria grava quem agiu e em nome de quem. A
criadora vê em “O que guardamos sobre as suas imagens” as contagens, a data, os
comprovantes de apagamento e os botões Suspender, Revogar e Apagar. Nenhuma
consulta atravessa `criadora_id`.

### D111 — Entrada com Google sem tirar a senha

O login por usuário/e-mail + senha continua sendo o caminho principal; o
Google entra como alternativa nos papéis todos. O fluxo é authorization code
com PKCE, iniciado por link (`/entrar-google`) porque o CSP usa
`form-action 'self'`; o retorno é `/auth/google/callback`, liberado no
middleware. As credenciais vêm de `GOOGLE_CLIENT_ID` e
`GOOGLE_CLIENT_SECRET`, e o retorno de `APP_BASE_URL` +
`/auth/google/callback` (ou `GOOGLE_REDIRECT_URI`). Sem as duas variáveis o
botão não aparece e a rota responde 503.

Segurança: `state` na sessão e conferido com `compare_digest`, PKCE S256,
escopos `openid email profile`, `email_verified` obrigatório e nenhum token do
Google guardado. O app não interpreta o `id_token`: troca o código no endpoint
do Google e lê o perfil com o `access_token` recebido por TLS.

Banco: `users.password_hash` passa a aceitar NULL (conta nascida no Google) e
a tabela `identidade_externa` guarda `(provedor, provedor_user_id)` único e
`(user_id, provedor)` único — hoje só `google`, com espaço para outros
provedores. Conta nova nasce com `email_verified = 1` e passa pelo onboarding;
o `username`, que o Google não fornece, é gerado do e-mail e ganha sufixo se
estiver ocupado.

Conta que já existe com senha não é ligada sozinha: a tela
`/auth/google/vincular` pede a senha atual uma vez, com o mesmo limite de 5
falhas em 15 minutos do login, e só então grava o vínculo. A auditoria registra
`login_google`, `cadastro_google` e `vinculo_google`, sem e-mail no detalhe.

### D112 — Base de referência da criadora (card V1)

O V1 separa o que a busca faz: o texto reúne candidatos; a imagem decide se o
resultado é dela. A base de comparação é montada em `referencia_imagem`, que
guarda **só números** (`hashes` em JSON, com pHash, dHash e wHash), a origem, o
tipo (`foto` ou `quadro_video`), o identificador da mídia de origem, a data, o
estado ativo e o `consentimento_id` que autorizou a linha. Não existe coluna de
pixels, nome de arquivo ou conteúdo: a foto é processada em memória e o vídeo
usa um temporário apagado no `finally`, inclusive quando dá erro. (D136 abriu
uma exceção: a foto do perfil público guarda uma prévia de 96 px em
`miniatura`; upload continua sem pixel.)

Cada imagem vira cinco variações — original normalizada, espelhada, recorte
central de 94% e duas escalas (padrão 384 e 256 px, `REFERENCIA_ESCALAS`) — e
cada variação gera os três hashes. Assim espelhar, recortar e redimensionar
continuam perto o bastante para o V2/V3 compararem. A deduplicação é pelo pHash
da variação original, por criadora, tipo e mídia de origem. O EXIF é descartado
antes de qualquer hash (a imagem é reconstruída só com os pixels).

Fontes: `perfil_publico` (até `REFERENCIA_AMOSTRA_PERFIL` imagens públicas do @
do Instagram já cadastrado, pelo fluxo existente do Instagram; o coletor K0 não
é usado porque ele recusa mídia de propósito), `upload_operador` e
`upload_criadora`. A mídia paga só entra por upload: foto pública não cobre o
conteúdo pago, e o card pede exatamente isso.

Vídeo: o upload valida por magic bytes, grava um temporário, cria
`referencia_job` e responde; o processamento roda em segundo plano, uma
extração a cada `REFERENCIA_VIDEO_INTERVALO_SEGUNDOS` (padrão 2 s) mais
mudanças de cena, com teto de duração e de quadros. O job é reservado no banco
antes de rodar (dois processos não pegam o mesmo) e o temporário some sempre.
No reinício, `limpar_temporarios` apaga órfãos e fecha jobs interrompidos.

Trava do V0: `referencias` chama `consentimento.avaliar(..., "imagem")` antes de
qualquer gravação, de novo a cada quadro do vídeo, e revogar cancela os jobs
pendentes em `referencia_job`. `apagar_dados_derivados` passou a apagar também
`referencia_imagem`, então revogar e “Apagar tudo” cumprem a promessa do V0 e
deixam o comprovante em `consentimento_apagamento`.

Telas: em Minha conta, a aba **Imagens** mostra “Suas imagens de referência: N”,
o formulário Adicionar (foto ou vídeo) e Apagar tudo, em linguagem simples. No
console do operador, a seção **Base de referência** mostra contadores, envia
arquivo, busca do perfil, desativa/apaga linhas e acompanha o progresso dos
jobs. Tudo filtra por `criadora_id` e o operador só alcança criadoras
atribuídas.

Limites (todos configuráveis): 10 MB por imagem, 60 MB por vídeo, 40 MP por
imagem (proteção contra bomba de descompressão), 120 s de vídeo, 60 quadros por
vídeo e 2.000 linhas por criadora. O FFmpeg vem do pacote `imageio-ffmpeg`
(sem depender de instalação no sistema) e, se faltar, a tela informa que o
processamento de vídeo não está disponível.

### D113 — Imagens dos candidatos (card V2)

O V2 fecha o outro lado da comparação: o texto reúne, a imagem valida. Cada
candidato salvo pela busca ganha um job em `candidato_imagem_job` (prioridade
média, dedup por `candidato_id`) e o processamento só acontece com o coletor
ligado e consentimento de imagem ativo. Nada roda em teste com o coletor
desligado, o que mantém a suíte determinística.

A imagem nunca é gravada: `coletor.buscar_imagem` reaproveita as proteções do K0
(só http/https, DNS/IP público em cada salto, limite por domínio, disjuntor,
teto por execução e auditoria em `coleta_log` sem conteúdo), aceita só JPEG, PNG
e WebP pelos magic bytes, recusa acima de 1 MB e de 20 MP e devolve os bytes em
memória. `candidato_imagem` guarda hashes (as mesmas cinco variações do V1), as
dimensões, o estado, o provedor, o tempo e uma miniatura de 64 px com desfoque
forte em JPEG de baixa qualidade (até 3 KB). O original sai de escopo no fim da
função.

Fontes, na ordem do card: miniatura do provedor, prévia da página
(`og:image`/`twitter:image`/`poster`, extraída do HTML no próprio coletor) e,
opcionalmente, um quadro de um trecho do vídeo de prévia. A opção de vídeo
(`CANDIDATO_VIDEO_AMOSTRA`) nasce desligada e usa `Range` para baixar no máximo
3 MB; o trecho vira um temporário, o FFmpeg extrai um quadro e o temporário é
apagado no `finally`, inclusive em erro. Se o servidor ignorar o `Range`, nada é
guardado.

Estados: `ok`, `sem_imagem`, `bloqueada`, `erro` e `ignorada_por_seguranca`. O
último cobre sinal público de conteúdo envolvendo menores: a imagem nem é
baixada, nenhum hash é gravado e o operador recebe a orientação de denúncia do
K0. Revogar o consentimento cancela a fila e `apagar_dados_derivados` passou a
apagar também `candidato_imagem` (hashes, miniaturas e jobs), mantendo o
comprovante.

Telas: o console do operador ganhou **Imagens dos candidatos**, com contadores
por estado, origem e provedor, tempo médio, “sem imagem” e o botão para andar a
fila. O texto público do site (home, onboarding e aviso do coletor) foi ajustado
para dizer que imagens públicas dos resultados são analisadas sem serem
guardadas e que rosto só roda com consentimento; **o texto segue provisório e
precisa de revisão jurídica antes de publicar**.

### D114 — Validação por imagem e faixas (card V3)

O texto reúne; a imagem valida. `validacao_imagem` compara os hashes do V2 com
todas as variações do V1 e exige concordância de pelo menos dois dos três tipos
(pHash, dHash e wHash) dentro de `VALIDACAO_HASH_BITS`. A nota da imagem usa o
pior tipo concordante — os três precisam estar perto — e guarda a referência e o
tipo que mais pesou para a explicação. Sem concordância suficiente, a nota é
limitada abaixo do limite de validação.

Antes de pontuar, a **lista de rejeição por hash** é consultada: se a imagem
bate com um resultado já confirmado como de outra pessoa com o mesmo nome, o
candidato vai direto para `improvavel`. A nota final combina texto, imagem e
rosto com pesos configuráveis, mas a faixa validada só existe com imagem (ou
rosto + imagem/texto forte) confirmando: texto sozinho nunca valida, e rosto
sozinho vai para a revisão (trava do card).

Faixas: `validado`, `duvida`, `improvavel` e `sem_imagem`, com limites
configuráveis. A decisão do dono foi a **opção B**: quando a imagem confirma, a
criadora ainda confirma “É meu” antes de qualquer aviso. O **modo sombra**
nasce ligado (`VALIDACAO_MODO_SOMBRA=1`): o sistema calcula e mostra as faixas,
mas não age sozinho; fora dele, a única ação automática é pedir a confirmação da
criadora. Nenhum aviso de remoção é enviado por este módulo.

Cada `improvavel`/`validado` entra na **amostra de auditoria** por sorteio
determinístico semanal (`VALIDACAO_AMOSTRA_PERCENTUAL`, padrão 5%), para o
operador conferir os erros da máquina. “É outra pessoa com o mesmo nome” grava
só os hashes em `rejeicao_hash` e arquiva os parecidos; “É meu” grava
`hash_vazado_confirmado` para o monitor de reupload. A decisão da máquina, a
decisão humana, o autor e as duas datas ficam em `avaliacao_candidato` para a
calibração (distribuição, precisão, cobertura, matriz máquina x humano e
simulação de limites na tela do operador). A criadora recebe só frases simples,
com o mesmo texto para todas as faixas.

### D115 — Reconhecimento facial (card V4)

Modelo aberto rodando localmente (ArcFace via ONNX), como o dono escolheu:
privado, sem enviar dado biométrico a terceiro. O modelo e os pacotes
`onnxruntime`/`numpy` **não** entram no repositório; sem `ROSTO_MODELO_ONNX` e
sem eles, o motor se declara indisponível e nenhuma nota é inventada. A licença
dos pesos precisa ser conferida antes de produção: os ArcFace mais populares
(InsightFace) são restritos a uso não comercial.

Só com `consentimento.exige_consentimento(..., "biometria")` ativo. As imagens
de referência do V1 alimentam `referencia_rosto`, que guarda **apenas** o
embedding cifrado (Fernet, chave `ROSTO_CHAVE`), a dimensão, a qualidade, a
pose, a origem e o `consentimento_id`; a foto não é guardada. A referência fica
“pronta” com `ROSTO_MINIMO_REFERENCIAS` vetores (padrão 3) de qualidade acima
do mínimo (nitidez e tamanho). Embeddings de candidato são calculados na mesma
memória da coleta do V2, comparados por cosseno (top-1) e **descartados**: fica
só `nota_rosto`, `n_rostos` e a data. O processamento roda dentro do job de
imagem, que já é a fila de prioridade média, para não baixar a imagem de novo;
há teto de tempo e relatório de duração.

Proteção de menores: o V2 já interrompe sinais de conteúdo com menores e o V4
tem o gancho de estimativa de idade (quando houver modelo); ao indicar possível
menor, não compara, não guarda, marca `ignorada_por_seguranca` e mostra ao
operador a orientação de denúncia. Revogar a biometria apaga as referências na
hora, limpa as notas de rosto, cancela jobs e deixa comprovante em
`consentimento_apagamento`; o botão “Apagar meus dados faciais” faz o mesmo a
pedido. Todo acesso aos embeddings é auditado sem conteúdo.

Limitações mostradas ao operador: luz, maquiagem, filtros, ângulo e pessoas
parecidas causam erro; por isso a trava do V3 continua valendo. Isto não é
aconselhamento jurídico: o tratamento de dado biométrico deve ser validado com
advogado (LGPD).

### D116 — Revisão com imagem (card V5)

A criadora vê só `duvida` e `sem_imagem`, em lotes de 10, com progresso e
“Pronto! Nós cuidamos do resto”. `validado` aparece na área informativa “O que
já identificamos para você”, com **Contestar** (volta para a fila como dúvida);
`improvavel` não aparece. Cada cartão mostra a prévia legível do V2 com
“Toque para ver o endereço”, que abre o site original em nova aba e registra o
toque em auditoria; a imagem em tamanho original não é servida por nós. “É outra pessoa
com o mesmo nome” cria a rejeição por hash e arquiva os parecidos; “É meu”
confirma a titularidade e alimenta os hashes de vazamento confirmado. O
“Desfazer” dura 5 segundos e reverte status, rejeições e arquivamentos em
cascata.

O operador vê números (texto, imagem, rosto, final), faixa, concordância, tipo
de hash, referência e número de rostos, além da explicação dada à criadora,
reclassificação manual e a fila separada da amostra de auditoria (confirmar ou
corrigir a máquina). Toda decisão humana entra na calibração e na visão
“máquina x humano” por semana. Tudo filtra por `criadora_id`; o operador só
alcança criadoras atribuídas. A tela usa as mesmas classes do design system,
funciona em 375 px e no desktop, nos temas claro e escuro, com texto
alternativo na miniatura e alvos de toque de 48 px.

### D117 — Onboarding cobre tudo o que a busca usa e termina com a busca

O passo a passo passou a ter quatro etapas: perfil e páginas, variações do
nome, imagens e rosto (opcional) e o aceite final. O passo das imagens registra
os consentimentos de imagem e de rosto — este último separado — e aceita fotos
ou vídeos de referência; pular também avança.

O aceite do passo 4 cria, quando não existe, e assina a autorização com o
escopo `monitoramento`: a busca só lê páginas públicas e nada é enviado a
ninguém. Avisos, denúncias e remoções continuam exigindo o contrato assinado.
Depois o onboarding é concluído, a busca inicial roda uma vez pelo mesmo
caminho de qualquer busca do site (ver D118) e a tela vai para a Revisão, que
mostra o andamento e se atualiza sozinha até terminar. Quem já tem autorização
ativa não é alterado.

### D118 — Uma busca só: onboarding, página web e agendador no mesmo caminho

A busca inicial era um fluxo próprio: rodava as mesmas consultas em todos os
provedores configurados numa execução só e tinha limite de consultas próprio.
Por isso o resultado não batia com o da busca da página web, e cada consulta
era paga duas vezes. Agora o onboarding, a página web e o disparo depois do
contrato chamam a mesma função: provedor padrão configurado, termos e sites do
painel, limite de consultas do painel e uma execução por vez. O executor de
segundo plano também é um só; a função antiga de execução virou um adaptador
fino, para não duplicar registro de status e de pontuação.

### D119 — Um cadastro só no passo 1: qualquer plataforma e a página junto

O passo 1 oferecia um seletor de plataforma com uma única opção, o Instagram,
e escondia as outras atrás de "Adicionar outro perfil"; quem publica na Privacy,
no X, na Fatal Fans ou no TikTok não tinha como escolher a plataforma na
primeira linha. Agora o seletor lista todas as plataformas oferecidas no
cadastro, com o Instagram já marcado.

A tela também tinha dois formulários — o do perfil e o de "Suas páginas" —, o
que fazia a criadora cadastrar duas vezes na mesma etapa. Os links da bio já
entram sozinhos como páginas oficiais desde `registrar_perfil_instagram`; por
isso o endereço passou a ser um campo opcional do mesmo formulário de perfil,
salvo no mesmo envio. A lista de páginas fica só como informação, e as rotas
`/onboarding/paginas` e `/onboarding/paginas/continuar` deixaram de existir.

### D120 — Perfis de X, TikTok, Privacy e Fatal Fans conferidos como no Instagram

O cadastro já mostrava um cartão com os dados públicos do perfil e perguntava
"Essa é a sua conta?", mas só o Instagram, o TikTok, o Bluesky e as páginas com
Open Graph tinham fonte, e cada plataforma era um `if` no código. Agora há um
registro só de plataformas (`app/core/plataformas_perfil.py`) com domínios,
expressão do @, URL do perfil e a ordem das estratégias. O operador liga,
desliga, reordena e corrige o modelo de URL sem mexer no código (console em
`/admin/perfis`); o registro padrão cobre as cinco plataformas pedidas e as
demais contas já cadastradas seguem funcionando. Os modelos seguem os
endereços reais: o perfil da Fatal Fans fica em `fatalfans.com/<arroba>` e o da
Privacy em `privacy.com.br/checkout/<arroba>` — nas duas a assinatura fica na
própria página do perfil, então não existe URL de checkout separada.

A consulta virou uma cadeia por plataforma: oEmbed (TikTok), API pública
(Bluesky), SerpApi do perfil (Instagram), leitura da página pública pelo
coletor (K0) e, por último, busca no Google pela SerpApi. A criadora também
pode colar o link do perfil: a plataforma e o @ são extraídos do link, e só
esquemas http/https passam. O resultado sempre tem um estado — encontrado,
vários candidatos, não encontrado, bloqueado ou erro — e a tela da criadora só
mostra o que importa; o motivo técnico fica no registro do operador, junto com
a duração e a taxa de sucesso por estratégia.

O avatar nunca é incorporado direto do site de origem: o site serve a imagem em
`/perfil-foto/...` a partir do coletor, em memória, com cache curto. A consulta
bem-sucedida fica em cache por plataforma e @ (24 h por padrão) e há limite de
tentativas por criadora por dia, para caber no plano da SerpApi. Ao confirmar,
o perfil guarda a data, o tipo de confirmação (`com_previa` ou `sem_previa`) e
um resumo do que foi mostrado; as variações do nome continuam vindo do passo 2,
que já lê todas as arrobas monitoradas.

### D121 — Passo 1 cadastra uma conta por vez

O passo 1 juntava nome, uma linha de plataforma e @, o "Adicionar outro perfil"
que empilhava linhas, o campo do site, a lista de páginas e três botões na mesma
tela — parecia um lote para preencher de uma vez. Agora a tela mostra uma conta
só: plataforma, @, "Salvar esta conta" e, depois do primeiro perfil, um
"Continuar para o próximo passo" separado. O "Adicionar outro perfil" saiu do
passo 1 (a página de configurações mantém as linhas extras, para quem já usa o
monitoramento), o campo do site ficou recolhido em "É seu site ou loja?" e o
nome só é pedido quando ainda não existe um.

O envio continua no mesmo endpoint e o servidor ainda aceita várias linhas, para
não quebrar a página de configurações e as rotas antigas; a diferença é que o
passo 1 manda uma conta e a criadora vê a lista crescer linha a linha.

### D122 — A confirmação do perfil só aceita link de perfil

A consulta de reserva pelo Google (`serpapi_site`) aceitava qualquer link do
domínio que tivesse o @ em algum trecho do caminho. No X, a busca devolve muito
mais posts do que a própria página (`x.com/fulana/status/123`), então cada post
virava um "candidato" e o modal "Essa é a sua conta?" listava posts com título
de tweet em vez da conta.

Agora o link só entra se o caminho tiver exatamente o formato do modelo da
plataforma (`x.com/<@>`, `privacy.com.br/checkout/<@>`), o que deixa de fora
post, mídia e busca. Resultados que apontam para o mesmo @ contam uma vez só,
para a barra no fim ou o domínio alternativo não duplicarem o candidato.

### D123 — Conexões PostgreSQL vêm de um pool

Cada `conexao()` abria um `psycopg.connect` novo. Uma tela que consulta o banco
muitas vezes (o onboarding, por exemplo) pagava handshake e autenticação em cada
consulta e ainda deixava o PostgreSQL com uma conexão a mais por requisição
simultânea. Agora a aplicação mantém um `psycopg_pool.ConnectionPool` por
processo, com uma conexão já aberta e até oito simultâneas; quem precisa do
banco espera a vez em vez de abrir outra conexão. `conexao()` continua com o
mesmo contrato — `commit` no fim, `rollback` em erro —, então nenhuma consulta
mudou.

O pool só existe quando há `DATABASE_URL`; a suíte continua no SQLite. Se
`psycopg-pool` não estiver instalado, cai de volta para a conexão avulsa e
registra um aviso, para um deploy antigo não parar. A abertura é em segundo
plano, então o banco indisponível no boot não impede o app de subir.

### D124 — A busca inicial segue sem o Instagram

A busca de vazamentos começa pelo Instagram e, quando a SerpApi respondia que
não existia perfil público com o @ informado, a execução inteira era
interrompida — nenhuma consulta de texto rodava. No onboarding isso aparecia
como uma primeira busca que não trazia nada: o @ do Instagram recém-cadastrado
(perfil privado, sem publicações públicas ou fora do ar naquele momento) bastava
para derrubar tudo, mesmo com os perfis monitorados já preenchidos.

Agora o @ do Instagram vem do perfil que a criadora cadastrou, não do
`public_handle`, e a falha do Instagram só interrompe a busca quando esse @ é a
única fonte possível das consultas (contas antigas, sem perfil monitorado). Com
perfis cadastrados, as consultas saem deles e a busca de texto continua; o
motivo do Instagram não consultado segue no status da execução.

### D125 — O passo 1 tem um campo só, e a busca mostra as contas

O passo 1 pedia o nome público, a plataforma e o @, e a criadora precisava
saber em qual plataforma estava. Agora há um campo só — o @ ou o link do
perfil — e o botão "Buscar minhas contas": a busca roda em todas as plataformas
oferecidas (ou só na do link colado) e devolve em tela as contas encontradas,
com foto, nome e @. Cada uma é confirmada no mesmo modal de antes ("Essa é a
sua conta?") e, ao confirmar, já é salva; a lista continua ali para ela
confirmar as outras.

O nome público não virou campo: continua sendo o termo das buscas de texto,
então passa a vir do nome que aparece no perfil confirmado — e, sem nome
público no perfil, do próprio @. Quem já tem nome (admin, conta antiga) fica
com o seu. O passo 1 segue exigindo perfil e nome, mas ela não digita mais o
nome.

### D126 — A busca na web é a criadora e o botão

A página de busca pedia o provedor (SerpAPI ou TinyFish), o período, os termos,
os sites e o limite de consultas — uma configuração a mais para o admin manter
e que a criadora não faz no cadastro. Agora a página tem um formulário só: o
seletor de criadora e o botão "Buscar".

O provedor é o que o servidor já usa no onboarding e no agendador
(`agendamento.provedor_padrao()`), o período é "qualquer data", e termos, sites
e limite continuam vindo dos padrões de `consultas_vazamento`. A configuração
saiu da tela, junto com a rota que a salvava: um lugar só define o que a busca
usa. O aceite do passo 4 do onboarding, que autoriza o monitoramento, segue
sendo a autorização — a página não pede um segundo consentimento a cada busca.

### D127 — A busca é uma estratégia, e o admin manda nela

Termos, sites, modelos, limite, provedor e período viviam em constantes e em
`app_settings` sem tela. Agora existe uma **estratégia de busca**: um registro
com nome, descrição e uma configuração validada, editável em
`/admin/estrategias`. A tela lista as estratégias em cartões (abrir, duplicar,
tornar padrão, excluir) e a edição fica em blocos recolhíveis — termos e sites,
modelos, volume e provedor, busca por imagem, pontuação e pós-busca — com uma
prévia das consultas geradas para um @ de exemplo. A prévia é recalculada pelo
servidor a cada mudança de campo, com os mesmos campos do salvar, então ela não
diverge do que seria gravado.

A **estratégia padrão** nasce na instalação com os valores que a busca já usava:
M1 e M2, 18 consultas, termos e sites de `consultas_vazamento`, país `br`,
idioma `pt`, safe search desligado, Lens com 2 imagens, limiares 30/60 e os três
passos de pós-busca ligados. Toda conta nova é vinculada a ela no próprio
`criar_usuario`; contas antigas foram preenchidas na migração. O vínculo fica em
`users.estrategia_busca_id` e o admin troca na edição do usuário (e já escolhe
no cadastro de um usuário novo).

A busca do onboarding, a página de busca e o agendador passam a resolver a
estratégia da conta antes de montar as consultas: a mesma regra vale para as
três entradas. Sem vínculo (ou sem tabela), o resolvedor cai na padrão.

Regras de exclusão: a padrão não pode ser excluída (é preciso eleger outra) e
uma estratégia usada por qualquer conta também não — a tela pede para trocar o
vínculo dessas contas antes. O banco garante uma única padrão por vez com um
índice parcial. Os pesos internos da pontuação continuam fixos; só os dois
limiares entram na estratégia.

### D128 — Estratégia em linguagem de operação, com dois modos

Os cards de estratégia do Trello viraram uma evolução da tela de D127, sem
migração destrutiva:

1. **Nomes humanos.** M1 a M5, F, Lens e `site_m4` continuam só no código e no
   banco. A interface usa "@ + termo de vazamento", "Nome + site já confirmado",
   "Variações de tipo de conteúdo", "Busca em site específico", "Formato antigo
   (legado)" e "Busca reversa por imagem", com ajuda curta em cada campo. Um
   filtro Jinja (`bloco`) traduz o código também no histórico e nos logs.
2. **Um bloco de site.** O antigo foco (F) e o antigo M4 viraram o bloco "Busca
   em site específico", com quatro origens marcáveis: focos do operador, hosts
   confirmados, lista inicial e sites de vazamento. A ordem de prioridade é essa;
   consulta repetida entra uma vez. O foco continua entrando sempre, como antes;
   o bloco liga as outras origens. Estratégia antiga com `site_m4` vira origem
   "hosts confirmados"; `usar_focos` vira "focos".
3. **Lista inicial de hosts.** `dominio_suspeito` recebeu uma semente idempotente
   com hospedagens e índices de arquivos (bunkr, pixeldrain, gofile, cyberdrop,
   mega, mediafire, saint, imgbox, jpg5). Só entra o que ainda não existe; a
   origem `lista_inicial` marca o que veio da semente. O bloco de nome + site usa
   a lista com o interruptor ligado por padrão, sem exigir aprovação prévia.
4. **Exclusão e contexto.** A estratégia tem termos de exclusão; cada conta tem
   exclusão e contexto próprios. Exclusão vira `-termo` nas consultas de nome e
   penaliza 15 pontos (até 30) quem traz o termo no título/trecho; contexto entra
   nas consultas de nome de nome comum/homônimo e soma 8 pontos (até 16).
5. **Perfil do nome.** `users.perfil_nome` (não definido, raro, comum, homônimo
   famoso) e a tabela `perfil_nome_estrategia` guardam a sugestão. O sistema só
   sugere: a conta mostra "Aplicar", "Manter a atual" ou deixa o admin escolher.
   A origem do vínculo (`padrao_automatica`, `sugerida_aceita`,
   `escolhida_manualmente`, `mantida_manual`) fica em `users.estrategia_origem`.
6. **Receitas prontas.** Sete estratégias são semeadas uma vez, por nome, sem
   tocar na padrão: Equilibrada, Econômica, Ampla, Cirúrgica por site, Só
   identidade, Nome comum e Homônimo famoso. A receita de homônimo exige imagem
   validada para marcar provável vazamento (`exigir_validacao_imagem`).
7. **Provedores em paralelo.** `provedor=todos` roda a mesma consulta em todos
   os provedores de texto configurados, com limite de concorrência e tempo por
   consulta. Falha de um não derruba a busca: o erro fica no resumo e os
   resultados são unidos por URL normalizada, guardando de qual(is) provedor(es)
   veio cada um. A cota é contada por provedor (`chamadas_por_provedor`).
8. **Rosto só com autorização.** O passo de validação por rosto consulta os
   consentimentos de imagem e biometria na hora da execução. Sem os dois, o passo
   é pulado e o motivo fica no resumo da busca; quando roda, a auditoria registra
   a versão do termo. Revogar já cancelava a fila de imagens. A retenção de dados
   biométricos é um campo da estratégia, sem valor padrão (0 = a definir).
9. **Varredura inicial e monitoramento.** Os mesmos campos (período, teto,
   blocos, imagem e pós-busca) existem em dois conjuntos: `varredura_inicial` e
   `monitoramento`. Conta sem `varredura_inicial_em` roda a inicial e grava a
   data; depois entra no contínuo. O admin pode refazer a varredura completa. A
   prévia mostra as consultas dos dois modos separadas, e cada execução grava o
   modo.
10. **Rendimento.** `consulta_log` ganhou estratégia, provedor, modo, chamadas,
    resultados e candidatos. A tela `/admin/estrategias/rendimento` agrupa por
    bloco, estratégia, provedor, criadora e origem do vínculo, com CSV e as
    faixas de nota contra o desfecho humano. A calibração só sugere; nenhum corte
    muda sozinho.
11. **Escalada.** Regra fixa "se condição então ação", desligada por padrão:
    menos de X candidatos novos ou N buscas seguidas sem novidade; ação é rodar a
    varredura inicial, outra estratégia ou ligar as variações de conteúdo uma
    vez. Proteções: máximo por semana e por mês, sem encadear escalada. A decisão
    fica em `escalada_busca_log` e a próxima execução é marcada em
    `users.escalada_pendente`, consumida uma única vez.

### D129 — Nomes claros nos botões e prévia inteira da imagem

Na fila de revisão, os botões deixaram de ser “É meu / Não é”: agora são
**Vazado** (`leaked`), **Minha página** (`official`), **Outra pessoa**
(`not_me`) e **Não sei** (`unsure`). “Minha página” cadastra a URL como página
oficial da criadora (e alimenta o hash, quando existe); o “Desfazer” remove o
cadastro criado naquela ação, além de reverter o status. O filtro de status
`not_me` passou a se chamar “Outra pessoa”, e as telas que explicavam as ações
(home, onboarding e “Precisa de você”) usam os nomes novos.

A prévia da imagem dos candidatos deixou de ser a miniatura de 64 px borrada:
o V2 guarda a imagem inteira, sem corte e sem desfoque, no maior lado de 800 px
e com teto de 300 KB (`CANDIDATO_IMAGEM_PREVIA_BYTES`). A coleta prefere a
prévia da página (`og:image`) à miniatura do provedor, porque costuma ser maior;
a miniatura fica só como reserva. O card mostra a imagem com a proporção
original e oferece “Atualizar foto do site” para refazer a coleta de itens
antigos. Os avisos de conteúdo adulto e o toque registrado ao abrir o site
continuam.

### D130 — A foto do resultado já aparece ao abrir a fila

O card da fila de revisão não espera mais o clique em “Tentar trazer a foto do
site”: ao abrir a página, o card sem prévia pede a coleta sozinho (POST em
`/revisao/{id}/foto` com `Accept: application/json`) e troca o aviso “Buscando a
foto do site…” pela imagem inteira. Se o site não publica imagem, o aviso mostra
o motivo e o botão de tentar de novo aparece. O botão “Atualizar foto do site”
continua nos cards que já têm prévia. A coleta segue as mesmas regras do V2
(consentimento, coletor ligado e limites por domínio); nada é baixado sem isso.

### D131 — Ordem sugerida: página sua, nome com imagem, só nome

A fila de revisão ganhou a ordenação **Ordem sugerida**, que passou a ser o
padrão; “Maior nota” e “Mais recentes” continuam disponíveis. Ela usa o que a
busca e a validação por imagem já gravaram, sem baixar nada:

1. **Pode ser sua página** — perfil de rede social com o @ da criadora (`igual`)
   ou parecido (`parecido`): uma página que talvez seja dela e ainda não esteja
   cadastrada. O @ exato vem antes do parecido.
2. **Nome e imagem parecidos** — resultado com sinal do nome/@ nos motivos e
   imagem na faixa “validado” ou “dúvida” com nota acima do limite de
   improvável.
3. **Nome parecido, imagem diferente** — o nome/@ aparece, mas a imagem é
   improvável ou ainda não foi coletada.
4. **Outros sinais** — o restante, por último.

Dentro de cada faixa vale a similaridade da imagem e depois a nota do texto. A
ordenação acontece antes do agrupamento por álbum, então o card mostra como
principal o resultado mais forte do grupo. Com essa ordem ativa, o card ganha
um selo com a faixa e a explicação aparece junto do filtro.

### D132 — A fila mostra, filtra e decide por faixa, sem cortar a pista forte

A ordem sugerida ganhou o resto do caminho:

- **A pista forte não some pelo corte de nota.** Com a ordem sugerida e sem
  nota escolhida à mão, a consulta inclui perfil com @ igual/parecido e
  resultado com o nome/@ nos motivos mesmo abaixo do limiar, e os traz antes
  do limite de 2.000 (`revisao.sinais_fortes_condicao`). “Maior nota” e “Mais
  recentes” continuam respeitando o corte.
- **Contadores e filtro por faixa.** A tela mostra quantos resultados há em
  cada faixa e deixa ver só uma delas; os links de status e de aba passaram a
  levar junto os filtros e a ordem escolhidos.
- **Oficiais visível.** A aba “Oficiais” saiu de trás do código: mostra a
  contagem e o card avisa que aquela página já está cadastrada como da
  criadora.
- **Explicação da imagem no card.** A avaliação já gravava `explicacao`; ela
  agora aparece no card para a equipe.
- **A foto coletada reordena o card.** O POST de `/revisao/{id}/foto` devolve a
  faixa atualizada e o JS sobe o card para o lugar certo e troca o selo, sem
  recarregar a fila.
- **Domínios repetidos diluídos.** Dois cards seguidos do mesmo site só ficam
  juntos quando não há outro domínio disponível (`revisao.diluir_dominios`).
- **Decisão em lote.** Um checkbox por card (com todos os ids do grupo) e uma
  barra com as quatro decisões; o endpoint passou a abrir `grupos` separados
  por vírgula.
- **Como cada faixa está acertando.** Para a equipe, um resumo por faixa com
  vazados, descartados e em aberto; a taxa usa só o que já foi decidido.
- **`motivos_json` é JSONB em produção.** Comparar a coluna direto com o texto
  do motivo quebrava no PostgreSQL (`invalid input syntax for type json`) e
  derrubava a fila; a condição passou a comparar o texto tirado de
  `CAST(... AS TEXT)`, em minúsculas, que vale nos dois bancos.

Nada aqui muda o que a criadora vê além do necessário: os cards continuam
iguais, só mais bem ordenados.

### D133 — A criadora passa a trabalhar numa tela só

A revisão com imagem era uma segunda fila, com o mesmo item pendente aparecendo
duas vezes e vocabulários diferentes (“Vazado” × “É meu”). A tela separada foi
unificada em `/revisao`:

- **Tudo na mesma ordem.** Resultado com `duvida` ou `sem_imagem` entra na fila
  principal, misturado na ordem sugerida, mesmo com a nota de texto abaixo do
  corte (`_IMAGEM_EM_DUVIDA`, um `EXISTS` em `avaliacao_candidato`). O selo diz
  “imagem em dúvida” ou “sem imagem para comparar” e a explicação da imagem
  aparece para a criadora.
- **Uma decisão por card.** No card da própria criadora, os botões são “É meu”,
  “É outra pessoa com o mesmo nome” e “Não sei”, que gravam o status, a rejeição
  por hash e o arquivamento em cascata dos parecidos — o mesmo caminho de antes.
  “É uma página minha” continua disponível. O operador e o admin seguem com o
  vocabulário de operação.
- **Desfazer único.** O painel de desfazer da fila passou a aceitar as rejeições
  e as faixas arquivadas; `/revisao/desfazer` chama o desfazer da imagem quando
  a decisão veio do card com imagem, inclusive removendo o vazamento criado.
- **Sem tela extra.** “O que já identificamos para você” (com “Contestar”) e o
  “Reconhecimento facial” ficaram recolhidos no fim da fila, visíveis só para a
  própria criadora. `/revisao/imagem` redireciona para `/revisao` (links e
  favoritos antigos continuam valendo) e o template `revisao_imagem.html` saiu.

### D134 — Lens só com a mesma foto, e sem os +35

As lojas que apareciam na fila (produto de meia-calça em manequim) vinham dos
`visual_matches` do Google Lens: imagens apenas parecidas com a foto de
referência, lidas junto com `exact_matches`. O Lens continua ligado, mas só
`exact_matches` viram candidato.

- **Sem bônus.** O resultado vindo da imagem deixou de ganhar 35 pontos em
  `pontuacao.avaliar`; ele continua contando como sinal de identidade
  (`sinal_identidade`), mas a nota é só a do texto.
- **Mesma fila.** Como a imagem não empurra mais o item para cima do corte, a
  foto igual entra na validação mesmo com nota de texto abaixo de 30 — e segue
  na fila única de `/revisao`, sem tela ou lista separada. A faixa (`validado`,
  `duvida`, `sem_imagem`, `improvavel`) decide onde ela aparece.

### D135 — As imagens base ficam visíveis na própria revisão

A criadora não tinha como saber com o que o app compara: a base de referência
só aparecia em `/conta?secao=imagens` (contadores, envio, apagar) e, para a
equipe, no console do operador. A fila de `/revisao` ganhou o botão
**Fotos de comparação (N)**, recolhido, só na visão da própria criadora.

- **O que ele mostra.** Quantas fotos, quantos quadros de vídeo e de quantos
  vídeos existem na base ativa, separados por origem (enviadas por ela,
  enviadas pela equipe em nome dela, lidas do @ público), com data de cada uma
  e o limite da conta. Quando a base está vazia, o painel diz que é por isso
  que aparecem resultados “sem imagem para comparar” e leva para
  `/conta?secao=imagens`. Quando o consentimento está desligado, avisa que a
  base não é usada e leva para Autorização.
- **Sem foto guardada.** Cada imagem aparece pela impressão digital de 64 pontos
  (o pHash da variação original) desenhada como um quadro 8x8. Nenhum pixel é
  gravado, então não existe foto para mostrar: mudar isso seria mudar a
  promessa do card V1, e não foi feito aqui. (Revisto em D136: a foto do perfil
  público passou a mostrar uma prévia pequena.)
- **Um vídeo é um item.** Os quadros de um mesmo vídeo aparecem juntos (“Vídeo ·
  data · N quadros”) em vez de ocupar a tela com dezenas de quadros.
- **Só para a criadora.** Operador e admin continuam com a base no console do
  operador; a fila deles não muda. Nada de ids internos: origem, data e
  contagens, em linguagem de tela.

### D136 — A foto pública do perfil guarda uma prévia; o upload continua sem pixel

A criadora pediu para ver as fotos de comparação, não só a impressão digital
(D135). Guardar a foto que ela envia mudaria a promessa do V1 (“nenhum pixel”),
então a exceção ficou do lado do que já é público:

- **Só `perfil_publico`.** A foto lida do @ do Instagram já está na internet.
  Dela fica uma prévia de 96 px em JPEG (qualidade 70, `data:` URI em base64) na
  coluna nova `referencia_imagem.miniatura`. A imagem chega sem EXIF
  (`_abrir_imagem` reconstrói só os pixels), então a prévia também não leva
  metadado.
- **Upload nunca guarda pixel.** Foto de `upload_criadora` e `upload_operador`
  continua só com hashes, e a coluna fica vazia. Quadro de vídeo também não
  ganha prévia: vídeo só entra por upload.
- **A listagem não engorda.** `listar_referencias_imagem` continua sem a coluna;
  `listar_miniaturas_referencia` traz só id e prévia. O painel de `/revisao`
  usa `<img>` quando há prévia e a impressão digital de 64 pontos quando não há
  — a foto enviada aparece pelo desenho, como antes.
- **Apagar continua apagando.** `apagar_referencia` e `apagar_tudo` removem a
  linha inteira, prévia incluída; nada de prévia órfã.
- **Base antiga ganha prévia sem duplicar.** A dedup por pHash impede
  reimportar a mesma foto pública, então reler o perfil não criaria a prévia
  nas linhas que já existiam. Quando o hash já está na base,
  `atualizar_miniatura_referencia` preenche a prévia dessa linha se ela ainda
  estiver vazia; a contagem de imagens não muda.

### D137 — Base limpa: link do e-mail, WhatsApp e uma revisão só

Três consertos pequenos que atrapalhavam as fases seguintes.

- **Link do e-mail com o endereço certo.** `avisos.url_da_fila()` usava
  `http://localhost:3000` como padrão; passou a usar `http://localhost:8000`,
  o mesmo do compose, do OAuth e do README. Quando `APP_BASE_URL` está vazio no
  boot, `avisos.avisar_base_url_ausente()` registra um aviso no log — sem isso,
  todo e-mail aponta para a máquina de quem programou. Os links de
  `/acompanhar` seguem a mesma variável.
- **WhatsApp em variável.** O número da equipe saiu do código: `WHATSAPP_EQUIPE`
  aceita o link completo ou só o número com DDI e tem o número atual como
  padrão, então nada muda sem configuração. Os 7 pontos (home, conta,
  acompanhamento) usam o mesmo helper.
- **Uma revisão só.** `GET /operador/imagens` responde 303 para
  `/revisao?target_user_id=...` e o menu do operador passou a ter um único item
  de revisão, apontando para `/revisao` (antes ele só chegava à fila pela tela
  duplicada). O redirecionamento mantém a checagem de atribuição: quem não tem
  a criadora recebe 403 na fila. As rotas POST antigas continuam existindo para não
  quebrar chamadas, mas a tela de calibração e amostra de auditoria ficou sem
  entrada pelo menu; se voltar a ser necessária, entra dentro de `/revisao`.

### D138 — A criadora é avisada quando o conteúdo sai do ar

O único momento que o produto promete — o link sair do ar — não era comunicado.
A criadora só descobria entrando em `/acompanhar`.

- **Novo tipo `removido`.** E-mail curto com a contagem de links, os sites
  (sem título, trecho ou imagem) e o link de `/acompanhar`. Assunto “1 conteúdo
  saiu do ar” ou “N conteúdos saíram do ar”.
- **Gatilho e idempotência.** `db.atualizar_status_acao` e
  `db.marcar_acao_enviada_pelo_operador` chamam `avisos.notificar_remocao`
  quando o status vira `removido`. A chave `removido:{criadora}:{ação}` faz
  repetir o status não duplicar o e-mail; falha de SMTP não derruba a mudança
  de status.
- **Preferências novas na conta.** `preferencia_aviso` ganhou
  `email_removido` e `email_retorno`, com padrão ligado (é o resultado que a
  pessoa pagou para ter) e migração idempotente nos dois bancos. As caixas
  aparecem em `/conta?secao=perfis`, junto dos avisos que já existiam.
- **“Voltou a aparecer” com preferência própria.** `notificar_reuploads`
  passou a respeitar `email_retorno` em vez de `email_scan`; o formato e a
  linguagem do e-mail de reupload ficam para a próxima rodada (item 2 da fase),
  assim como o envio por lote (item 4).

### D139 — A busca do passo 1 cobre as contas que a criadora usa de verdade

O passo 1 procurava em cinco plataformas (Instagram, Privacy, X, Fatal Fans e
TikTok). Quem tem link na bio, Reddit, Facebook ou OnlyFans digitava o @ e não
encontrava as próprias contas — e conta não encontrada é conta sem foto.

- **Duas plataformas novas no registro.** `redlinks` (`redlinks.bio/<nome>`) e
  `reddit` (perfil em `reddit.com/user/<nome>`, com o link curto `/u/<nome>`
  lido como o mesmo perfil: `user` entrou na lista de trechos de caminho que
  não são o @, junto de `u`). As duas começam pelo coletor e caem na busca do
  Google, como Privacy e X; a página da Redlinks devolve título e prévia, então
  o perfil vem com nome e foto.
- **Ofertadas no passo 1.** `PLATAFORMAS_OFERECIDAS` passou a ter OnlyFans,
  Linktree, Redlinks, Reddit e Facebook além das cinco anteriores. Link colado
  continua consultando só a plataforma do link; @ solto procura em todas; o que
  já está salvo volta marcado.
- **A foto que o coletor já lia e não chegava à tela.** `coletor.ler_pagina`
  devolvia estado, título, texto e hash, mas não `previa_imagem` (nem
  `descricao`) — justamente o que `perfil_publico._coletor` procura para montar
  nome, bio e avatar. Resultado: **toda** conta encontrada pela leitura da
  página (X, Privacy, Fatal Fans, OnlyFans, Linktree, Facebook, Redlinks,
  Reddit…) aparecia só com as iniciais, e só Instagram (SerpApi) e TikTok
  (oEmbed) tinham foto. As duas chaves passaram a ser devolvidas; a leitura
  continua sem HTML bruto, e a imagem segue sendo um endereço que só o
  `buscar_imagem` baixa, em memória.
- **Foto com uma nova tentativa.** O avatar é servido por `/perfil-foto/...`
  a partir do coletor. O log de produção mostrava 404 passageiro nesse
  endereço (o site de origem recusou a leitura naquele instante). Agora, quando
  a imagem falha, a tela pede uma vez mais ao **nosso** endereço (com `?nova=`)
  antes de cair nas iniciais. A regra de nunca incorporar a foto direto do site
  de terceiros continua: o navegador só fala com o nosso site.
- **Custo.** Perfil em cache não consome tentativa do dia, então repetir a
  mesma busca continua barato; a primeira busca de um @ passou a consultar dez
  plataformas em vez de cinco, e o teto diário de tentativas por criadora
  segue o mesmo.

### D140 — A foto da conta encontrada não fica atrás do login

Depois do D139 as contas continuavam aparecendo sem foto no passo 1. O log de
produção mostrou o motivo: a busca devolvia seis contas com endereço de avatar
e os seis pedidos a `/perfil-foto/...` respondiam **303 See Other**
(redirecionamento para o login). O avatar é público — a mesma imagem que
qualquer pessoa vê na plataforma —, mas o caminho caía na regra "sem sessão,
vai para o login". Agora `/perfil-foto/` está na lista de caminhos que não
pedem sessão, junto de `/static/`. Nada de dado da criadora passa por ali: só a
imagem do perfil consultado, sem HTML e sem conteúdo.

- **Entrada de cache sem foto é consultada de novo.** O cache passa a guardar
  uma versão do que foi salvo. Entrada gravada antes da prévia da página (sem
  avatar e sem versão) é descartada uma vez e a consulta é refeita; depois
  disso a entrada nova já nasce com versão e volta a valer 24 h. Perfil em
  cache com foto continua sendo servido sem consultar nada.
- **Endereço do avatar guardado também na memória.** O `/perfil-foto/...`
  procurava o endereço só no cache do banco: quando o pedido da imagem chegava
  depois de o cache expirar (ou caía em outro processo), a conta aparecia sem
  foto mesmo tendo sido encontrada. O endereço resolvido fica agora 24 h na
  memória da execução, antes do cache do banco.
- **Miniatura embutida.** Parte dos resultados do Google traz a foto do perfil
  embutida (`data:image/...`), não como endereço. O servidor decodifica e serve
  esses bytes direto (JPEG, PNG ou WebP, até 1 MB), sem baixar nada de fora.
- **Motivo no log.** Quando o avatar não vem, o log diz qual foi a recusa
  (`site_recusou`, `captcha`, `http_404`…) e o endereço, para não ficar só o
  404 na tela. Vai como **aviso**, não como informação: o app não configura
  `logging`, então o nível `info` nunca chegou ao log do Render — foi por isso
  que a recusa do avatar ficou invisível até aqui.
- **O que continua fora do alcance.** X, Reddit, Linktree, Facebook e Instagram
  recusam a leitura da página por `robots.txt`/captcha; para elas a foto vem da
  miniatura do resultado do Google (SerpApi) — é por isso que Linktree aparece
  com foto e outra conta do mesmo @ pode não aparecer. Quando o Google não
  devolve miniatura, a conta mostra as iniciais: não insistimos nem contornamos.

### D141 — O limite do dia vale por perfil, e a conta guardada não some da busca

Depois da D140 a criadora refez a busca do passo 1 e só o Redlinks apareceu —
com foto. As outras contas, que antes apareciam sem foto, desapareceram da
lista.

- **Causa.** O `perfil_publico_tentativas_dia` (20) era contado como
  `COUNT(*)` das linhas de `perfil_resolucao`. Uma consulta de perfil grava uma
  linha por estratégia (o X, por exemplo, tenta `coletor` e depois
  `serpapi_site`), e a busca do passo 1 consulta as 10 plataformas de uma vez.
  Ou seja: uma única busca gastava as 20 tentativas do dia. Antes da D140 as
  buscas seguintes vinham do cache e não passavam pela checagem; com a
  invalidação única da entrada sem foto, todas caíram no limite, o endpoint
  descartou quem não veio de cache e a lista ficou só com o Redlinks (a única
  entrada que já estava com foto e versão novas).
- **Correção no limite.** `contar_resolucoes_perfil_dia` passou a contar
  perfis distintos do dia (`plataforma || '@' || arroba`). Uma busca do passo 1
  gasta 10, não 20 — é o desenho que o limite sempre descreveu. Configurável em
  `perfil_publico_tentativas_dia`.
- **Correção na lista.** A entrada antiga sem avatar continua sendo descartada
  para tentar de novo, mas agora fica de reserva: se a conferência nova não
  acontece (limite do dia, bloqueio ou erro) ou não acha a conta, o perfil
  guardado volta como encontrado, sem foto. Melhor a conta sem foto na lista do
  que a conta sumindo — foi exatamente o que ela viu. A reserva não é regravada
  no cache, então a próxima consulta tenta de novo.
- **O que não mudou.** Perfil em cache com foto continua sendo servido sem
  consultar; o limite diário continua existindo e a mensagem continua a mesma
  quando não há nem cache nem permissão para consultar.

### D142 — A base de comparação nasce junto com o perfil confirmado

A criadora perguntou por que "Fotos de comparação" mostrava 0 fotos com a busca
já rodando. O painel estava certo: a base só se enchia com envio dela em
`Conta → Imagens` ou com o botão do operador, e nenhum dos dois é o que o
produto promete no passo 3 ("a busca continua pelas fotos públicas do seu
perfil"). A origem existia no código (`importar_do_perfil`), mas ninguém a
chamava.

- **Gatilho automático.** Ao gravar o passo 1 com um Instagram ativo e ao
  registrar o consentimento de imagem (passo 3, ou a tela de autorização), o
  sistema enfileira uma leitura do @ confirmado e a processa em segundo plano,
  como se fosse um envio. Vale a ordem que acontecer: quem confirma o perfil
  depois do consentimento cai no passo 1; quem dá o consentimento depois do
  perfil cai no passo 3. A resposta dessas telas não muda por causa disso.
- **Uma vez só, de propósito.** Não relê quando a base já tem alguma foto
  pública nem quando já existe job de perfil (mesmo com erro). Assim, salvar o
  passo 1 várias vezes ou um provedor fora do ar não viram consultas em série.
  Para ler de novo, é um pedido explícito — o botão novo.
- **Botão na tela da criadora.** `Conta → Imagens` ganhou "Buscar fotos do
  perfil", que usa o mesmo caminho do console do operador
  (`enfileirar_perfil` + `processar_job`) em nome dela. Sem Instagram ativo, a
  tela explica que é preciso cadastrar um; com leitura em andamento, o botão
  fica desabilitado e o pedido duplicado é recusado no servidor.
- **O que continua igual.** Nada de pixel guardado: do perfil público fica só o
  hash e a prévia pequena que já existia (D136), e o upload comum continua sem
  prévia. A leitura respeita o consentimento de imagem, o limite da conta e o
  robots.txt de cada site — só a miniatura pública do resultado do Google é
  baixada.

### D143 — Uma fila só na revisão: faixa vira pista, não segundo filtro

A criadora abriu a revisão no celular e viu duas listas de coisas para revisar,
com totais diferentes: no topo "Novos (16)" com "Para você ver (12)" e
"Perfis parecidos (4)"; logo abaixo "Todas (14)" com "Pode ser sua página
(2)", "Nome parecido, imagem diferente (8)" e "Outros sinais (4)". As duas
fileiras de pílulas pareciam dois recortes concorrentes da mesma fila — e
"Pode ser sua página" já está dentro de "Perfis parecidos".

- **Escolhido:** a fileira de tipo (Tudo / Para você ver / Perfis parecidos) fica
  como o único conjunto de filtros da tela, para todos os papéis. A faixa da
  ordem sugerida deixa de ser uma fileira de pílulas e vira o seletor "Pista"
  no formulário de filtros da equipe (Provedor/Site/Nota/Data/Ordenar), com as
  contagens nas opções.
- **Alternativas:** (A) manter as duas fileiras e só reduzir o espaçamento — o
  problema é a duplicidade, não o tamanho; (B) manter a fileira de faixas e
  esconder a de tipo — a de tipo é a divisão que a criadora entende (fotos para
  ver x perfis parecidos) e é a que separa o que a imagem já validou.
- **Motivo:** a faixa continua explicando a ordem e aparece no selo de cada
  card ("Pode ser sua página", "Nome e imagem parecidos"…), então a criadora
  não perde a pista; quem precisa filtrar por ela é a equipe. Para ela sobra
  uma pilha de filtros: estado (Novos/No ar/…) e tipo do resultado.
- **O que não mudou:** `?faixa=N` continua filtrando a lista pela mesma regra
  (`revisao_core.filtrar_faixa`), a paginação continua levando a faixa junto, e
  o resumo "Como cada faixa está acertando" segue igual.

### D144 — O @ do perfil monitorado vale para a busca

A criadora achou o @ dela no passo 1, mas a busca na web recusava a conta com
"precisa completar o nome público e a arroba": o @ ficou guardado em
`perfil_monitorado`, e a página olhava só para `users.public_handle`. A
pendência do admin e a lista de criadoras repetiam o mesmo erro.

- **Escolhido:** um @ só para todas as leituras, por ordem: `public_handle`,
  depois o Instagram do perfil monitorado, depois os outros perfis monitorados e
  os arrobas descobertos na bio. Nome público e qualquer um desses arrobas já
  liberam a busca (`_perfil_pronto_para_busca`).
- **Alternativa descartada:** copiar o @ para `public_handle` só no momento da
  busca — gravaria dado sem a criadora pedir e deixaria a tela dela sem mostrar
  o que a busca vai usar.
- **Edição da criadora:** a tela do admin passou a listar os perfis
  monitorados, as páginas oficiais e os arrobas achados na bio; quando o campo
  do @ está vazio, ele aparece preenchido com o valor encontrado e é gravado ao
  salvar.
- **Menu:** "Busca na web" saiu do menu Mais da conta e ficou só em
  Administração, para o admin não ver duas portas para a mesma tela.

### D145 — O card de rosto não pede foto que o servidor não usa

A criadora viu "Faltam 3 imagem(ns) sua(s)" e entendeu que a busca só usava duas
fotos do perfil. O card conta vetores de rosto, não fotos, e ficava em 0 porque o
motor facial não está configurado no servidor (sem `ROSTO_MODELO_ONNX`,
`ROSTO_CHAVE` e `onnxruntime`/`numpy`). Nenhuma foto enviada subia o número.

- **Escolhido:** quando o consentimento de biometria está ativo e o motor não
  está disponível, o card diz que o motor de rosto não está ligado e que as
  fotos não viram referência. Diz também que isso não atrapalha a busca.
- **Texto do caso normal:** "Faltam N foto(s) com rosto nítido" no lugar de
  "imagem(ns)", com a frase de que a busca segue sem isto.
- **Sem consentimento:** o card diz que o rosto é reforço opcional e que a busca
  segue pelo nome e pelos perfis, sem foto.
- **O que não mudou:** o mínimo de 3 vetores, a criptografia, a trava do motor e
  a regra de que rosto sozinho nunca decide nada.

### D146 — O card de rosto some enquanto o motor está desligado

A criadora decidiu deixar o motor facial desligado. Mesmo com o texto novo da
D145, o bloco continuava na Revisão pedindo algo que o servidor não faz.

- **Escolhido:** o bloco de reconhecimento facial só aparece quando o motor
  está disponível ou quando já existe vetor guardado. Sem motor e sem vetor,
  ele não é renderizado.
- **Por que o vetor conta:** com vetor guardado, o bloco precisa ficar para
  manter o botão "Apagar meus dados faciais".
- **Sem mudança de código para ligar:** ao configurar o motor, o bloco volta
  sozinho, com o texto da D145.
- **Consentimento:** fica em Autorização, porque é ali que a criadora revoga o
  consentimento de biometria. Esconder essa tela tiraria o caminho de
  revogação.
- **Fora do escopo:** o modelo do operador (`operador_imagens.html`) não é
  renderizado por rota nenhuma; não foi tocado.

### D147 — O painel de decisão em lote ganha título e some quando não serve

O painel com "Marque os cards e decida de uma vez", a contagem e os botões
Vazado / Minha página / Outra pessoa / Não sei aparecia sem título, logo
abaixo das abas. Parecia um bloco solto, e os botões ficavam apagados porque a
decisão só vale depois de marcar cards.

- **Escolhido:** o painel ganhou o título "Decidir vários cards de uma vez" e
  uma frase que diz onde marcar ("Selecionar este card" em cada card) e por que
  os botões estão apagados.
- **Some quando não serve:** quando nenhum card da tela pode ser marcado (por
  exemplo, cards com imagem em dúvida, que não têm a caixa), o painel é
  escondido pelo `revisao.js`. O recurso em si continua igual.

## D148 — Salvar a decisão do card com imagem ("É meu", "É outra pessoa", "Não sei")

**Contexto:** no card com imagem em dúvida, tocar em "É meu" mostrava "Não foi
possível salvar agora." e nada era gravado.

**Causa:** o `revisao_imagem.js` mandava o formulário com `new FormData(form)`.
O `FormData` não inclui o botão que disparou o envio, então o pedido chegava
sem o campo `decisao`. O servidor recusava com 422 e a página só conseguia
dizer "Não foi possível salvar agora."

- **Escolhido:** o script guarda a decisão do botão tocado e a envia no pedido,
  como o `revisao.js` já faz com o campo `status`.
- **Sem mudança de servidor:** o endpoint `/revisao/imagem/acao` continua igual;
o 422 sem `decisao` é o comportamento correto.

## D149 — O modo automático usa o TinyFish, e a imagem continua no SerpAPI

**Contexto:** a busca por texto rodava sempre no SerpAPI, porque o modo
automático escolhia o primeiro provedor da lista `("serpapi", "tinyfish")`. O
TinyFish só era usado quando faltava a chave do SerpAPI, mesmo tendo cota diária
muito maior. O resultado era gastar a cota curta do SerpAPI e deixar a maior
parada.

- **Escolhido:** o automático passa a preferir o TinyFish
  (`agendamento.provedor_padrao()` e `provedores_da_estrategia()`). A ordem dos
  provedores de texto virou tupla fixa, também com o TinyFish primeiro, para a
  escolha não depender da ordem de um conjunto.
- **Imagem separada do texto:** a etapa do Lens depende da chave do SerpAPI, não
  do provedor de texto. Antes, com o TinyFish, o Lens era pulado sem aviso; agora
  ele roda e a chamada é contada na cota do SerpAPI. Com isso, trocar o texto
  para o TinyFish não tira a busca reversa por imagem.
- **Sem mexer em cota:** o limite de 30/minuto e o teto diário do TinyFish
  continuam iguais; a diferença é que agora é ele que atende o texto.
- **Estratégia salva manda:** estratégia gravada com provedor fixo (SerpAPI ou
  TinyFish) continua como está; o automático só vale para quem está em
  "Automático". Volume de consultas e blocos ligados continuam na estratégia.

## D150 — Os sites da busca vêm só da página Domínios

**Contexto:** a estratégia tinha uma lista própria de sites ("Sites de vazamento
conhecidos", até 20), separada da página Domínios. A busca usava as duas: os
domínios aprovados/página respondiam por foco, hosts confirmados e lista
inicial; a lista da estratégia só aparecia na origem "site de vazamento" e na
pontuação. Quem quisesse mudar os sites precisava editar dois lugares, e a lista
da estratégia repetia os padrões do código.

- **Escolhido:** a estratégia não guarda mais sites. `config["sites"]` passou a
  ser calculado por `estrategias_busca.sites_da_pagina()`, que lê os domínios
  **aprovados** em Admin → Domínios. A origem "Sites de vazamento conhecidos da
  estratégia" saiu; sobram foco, hosts confirmados e lista inicial.
- **Compatibilidade:** JSON de estratégia já salvo continua legível; a chave
  `sites` antiga é ignorada e substituída pela lista da página. Estratégia que só
  tinha a origem "vazamento" volta para a origem padrão (foco).
- **Efeito na nota:** a pontuação continua somando domínio aprovado; a lista
  digitada na estratégia não pontua mais. Para um domínio pontuar como
  vazamento, ele precisa estar aprovado na página Domínios.
- **Sem mexer em cota:** consultas por busca, blocos ligados e limite diário
  continuam na estratégia.

## D151 — A descoberta de contas usa o TinyFish Fetch e não gasta o SerpApi

**Contexto:** o botão "Buscar minhas contas" (só com o @) fazia uma busca no
SerpApi por site oficial — até 9 requisições por busca, 13 no cadastro inteiro.
A cota gratuita do SerpApi acaba rápido, enquanto o TinyFish tem Fetch para ler
páginas em lote.

- **Escolhido:** o @ vira o endereço do perfil em cada site oficial (os modelos
  de URL do registro de plataformas, já editáveis em Admin → Perfis) e o TinyFish
  Fetch lê todos em uma chamada (`POST https://api.fetch.tinyfish.ai`, até 10
  URLs por lote, `format=markdown`, `links=true`, `per_url_timeout_ms=45000`).
  Nenhuma busca no SerpApi e nenhum Search do TinyFish na descoberta.
- **Resposta casada pela URL:** `results[]` e `errors[]` são cruzados com cada
  URL candidata, nunca pela posição. Erro 404/410 vira "não encontrado";
  bloqueio, timeout ou página sem o @ vira "inconclusivo".
- **Marcador editável:** cada plataforma ganhou um texto opcional que prova que
  a página é do perfil; vazio exige o próprio @. Quem sabe se o perfil existe é
  a página: 404 não existe, página com o marcador existe.
- **Limites do Fetch:** contam URLs, não chamadas. `TINYFISH_FETCH_URLS_POR_MINUTO`
  (150) e `TINYFISH_FETCH_URLS_POR_DIA` (1000) passam pela mesma fila/Redis.
  HTTP 429 respeita `Retry-After` (uma espera curta; depois desiste), HTTP 402
  vira limite diário esgotado. Nada repetindo em loop: falha ou limite vira
  aviso e o cadastro continua.
- **Confirmação obrigatória:** cada site checado fica em `perfil_descoberta`
  (site, URL, status encontrada/confirmada/rejeitada/inconclusiva, provedor,
  data e consumo). A tela mostra nome, foto e link e pergunta "Encontramos estas
  contas, são suas?" com Sim, não é minha e adicionar depois. O perfil só entra
  em `perfil_monitorado` depois do "sim". Links da bio (Linktree etc.) viram
  sugestões.
- **Reserva no SerpApi:** só para site inconclusivo, só com chave e só com cota
  (consulta o saldo da conta, em cache de 10 minutos). O consumo da reserva é
  registrado separado.
- **Consumo por etapa:** `consumo_api` registra SerpApi, TinyFish Search e
  TinyFish Fetch por criadora em cada etapa (descoberta, importação de imagens do
  perfil, primeira busca, busca agendada) e aparece em `/admin/uso`.
- **Sem mexer em:** importação de imagens do perfil (SerpApi Instagram com cache
  de 24 h), primeira busca de vazados, Autorizações e varredura semanal.

## D152 — Página bloqueada ou genérica não vira conta na descoberta

**Contexto:** a Privacy devolve "Acesso Bloqueado — Privacy" (bloqueio do WAF)
no lugar do perfil quando o @ não existe, e a descoberta mostrava essa página
como conta encontrada, sem aviso. O mesmo valia para qualquer página aberta que
não mostrava o perfil.

**Causa:** `descoberta_contas._classificar` procurava o @ também no endereço
montado (`privacy.com.br/checkout/<@>`), então o próprio endereço provava a
conta. Além disso, a reserva no Google aceitava uma conta parecida
(`@marianax2` para `@marianax`) como se fosse a conta pedida.

- **Escolhido:** o endereço só conta como prova nas páginas de bio (Linktree,
  Redlinks); nas demais o @ precisa aparecer no título, na descrição ou no
  texto da página.
- **Bloqueio e página da marca:** título ou texto de bloqueio (WAF, acesso
  negado) e título só com o nome da plataforma viram "inconclusivo", não conta.
  Na confirmação do perfil, a página de bloqueio vira estado "bloqueado".
- **Conta parecida:** no Google, só há "encontrado" quando o @ do link é o
  mesmo @ pedido. Resultados parecidos viram candidatos para escolher.

## D153 — Fila de derrubada em /admin/derrubadas

**Contexto:** faltava uma tela única para o admin ver todos os vazados já
confirmados pelas criadoras, com o que pode ou não ser feito em cada item. O
item foi reaproveitado: é o `leak_reports` (link confirmado), sem tabela nova de
vazados.

**O que faltava e entrou na migração `_migrar_derrubadas`:**
- `leak_reports` ganhou `derrubada_status`, `derrubada_canal` e
  `derrubada_atualizado_em`; a tabela nova `derrubada_evento` guarda histórico
  com status, canal, nota, quem agiu e quando.
- `plano_limite` ganhou `permite_remocao` (0 no plano gratuito, 1 nos pagos) e
  `limite_remocao` (0 = sem cota; nenhuma cota foi inventada).

**Regras:** uma única função (`app.core.derrubadas.avaliar`) aplica plano,
autorização (status, vigência, escopo e perfil coberto pela `representacao`) e
cota. A tela usa essa função e toda ação a revalida no servidor. O status segue
`pendente → em_andamento → removido | recusado`, com `reapareceu` depois de
removido. O envio em lote recusa o lote inteiro se algum item estiver bloqueado.

## D154 — Resultado sem sinal da criadora não entra na fila

**Contexto:** a fila de revisão recebia álbuns genéricos do bunkr (e de outras
hospedagens) sem relação com a criadora. O motivo mostrado era só "termos
suspeitos: porn" e o domínio conhecido: domínio aprovado (+40) mais "porn"
(+10) passava do corte de 30 sem nada que ligasse o resultado a ela.

- **Escolhido:** `pontuacao.avaliar` devolve `sinal_identidade` e o fluxo de
  busca descarta o candidato sem esse sinal antes de salvar, mesmo acima do
  corte. O sinal continua sendo o @, o nome público, uma variante, o nome-base
  no título de host aprovado ou a imagem da criadora (Lens).
- **Palavra genérica:** "porn" saiu de `PALAVRAS_SUSPEITAS`; ela aparece em
  qualquer página adulta e não diz nada sobre a criadora.
- **Página do próprio site:** a página inicial (raiz, sem caminho nem consulta)
  e as listas de fórum (`/forums/...`) são sempre `falso_positivo`, mesmo que o
  título traga o nome da criadora. A mesma regra vale na captura da vigilância
  (`reupload._candidatos_para_salvar`).
- **Mantido:** `avaliar` continua devolvendo `indefinido` para nota alta sem
  identidade; o que mudou é que esses itens não são mais gravados na fila.

## D155 — Contadores das abas da revisão usam os mesmos filtros da lista

**Contexto:** a criadora viu "Novos (6)" e "Perfis parecidos (6)" com a lista
vazia logo abaixo ("Nada novo por aqui"). Os seis eram perfis de rede social
sem relação com ela, que a lista esconde.

**Causa:** o contador de estado vinha de `contar_painel_revisao` (pendentes com
nota acima do corte, sem olhar o tipo da fonte nem o perfil sem relação, e "No
ar" vinha de `leak_reports.situacao`), e o contador de tipo vinha de
`contar_candidatos_por_tipo_fonte` (todos os candidatos do estado, sem nota,
aba ou filtros). Nenhum dos dois aplicava a regra de visibilidade da lista.

- **Escolhido:** cada contador usa `contar_candidatos_revisao_filtrada` com os
  mesmos filtros da lista que ele abre. O estado aplica a aba atual; o tipo
  aplica o estado e os demais filtros, sem a própria aba. Item escondido (perfil
  sem relação, abaixo do corte) não conta em lugar nenhum.
- **No ar:** a aba conta candidatos com status `leaked`, como a lista mostra;
  a situação de remoção (`em_remocao`, `removido`) continua só no card e no
  painel.
- **Aba preservada:** trocar o estado mantém a aba de tipo escolhida.

## D156 — Telegram integrado (cards TG0 a TG6)

**Escolhas do dono:** agendador rodando dentro do site; opções A e B juntas;
prova por link e dados do post (sem captura de tela); denúncia só registrada e
acompanhada (o app não envia e-mail); grupos privados ou pagos só com
tratamento manual.

- **Leitura (A):** prévia pública `t.me/s/<canal>` pelo coletor seguro, sem
  conta do Telegram. **Leitura (B):** conta dedicada via API oficial (MTProto,
  Telethon) com `TELEGRAM_API_ID`/`TELEGRAM_API_HASH` no ambiente e sessão
  cifrada no banco (`telegram_sessao`) ou em `TELEGRAM_SESSION`. B só entra
  quando A não mostra o canal.
- **Canais:** tabela `telegram_canal` (username, nome, inscritos, status
  novo/monitorando/ignorado, atividade, último erro). Canais aparecem na seção
  “Sites de vazamento” de `/admin/dominios`; canal achado em resultado ou na
  descoberta entra como `novo` e só é lido depois de marcado como
  `monitorando`. Convites e grupos privados (`t.me/+`, `joinchat`, `c`) não
  têm leitura automática.
- **Posts e cursor:** `telegram_post` guarda só metadados e texto; cursor por
  canal (`ultimo_post_id`) e por criadora (`telegram_cursor_criadora`) evitam
  perder ou repetir post. Cada post novo vira candidato na fila atual, com a
  mesma pontuação, o mesmo consentimento de imagem e a mesma revisão; a prova
  fica em `resposta_bruta` (link, canal, inscritos, data, visualizações) e
  aparece no card.
- **Estratégias:** novos blocos M6 (“Telegram: @ + termo de vazamento”) e M7
  (“Telegram: canais conhecidos”), desligados por padrão para não mudar as
  consultas de quem usa a estratégia padrão. `telegram` entra como provedor
  próprio e em `todos`; o fluxo do Telegram respeita autorização ativa.
- **Agendador:** `scheduler.iniciar_agendador_no_site` sobe uma thread daemon
  no startup do FastAPI (`AGENDADOR_NO_SITE=1` por padrão; desligado nos testes
  e no serviço `scheduler` do compose). A cada ciclo lê os canais vencidos
  (intervalo padrão de 60 min, pausa de 2 s entre canais) e uma vez por dia
  reconfere as denúncias.
- **Denúncias:** tabela `telegram_denuncia` com status registrada/enviada/
  removida/sem_resposta, tipo app/DMCA/abuso, endereços oficiais
  (`dmca@telegram.org` e `abuse@telegram.org`) e próxima checagem. A rotina
  confere o post pela prévia (ou pela conta B) e avisa o operador quando ele
  continua no ar; nunca muda o status sozinha. A tela fica em
  `/admin/derrubadas`.
- **Risco assumido:** no Render gratuito o serviço web dorme; o agendador
  embutido só roda enquanto o site estiver acordado. A conta dedicada (B) pode
  ser limitada ou banida pelo Telegram.

## D157 — Contador diário do TinyFish no PostgreSQL

O teto diário (Search e Fetch) zerava a cada deploy porque vivia em memória
(sem Redis configurado). Agora cada reserva de `reservar_dia_tinyfish()` e
`reservar_dia_tinyfish_fetch()` vira uma linha da tabela `limite_uso_diario`
(`chave`, `dia` de Brasília, `total`), incrementada de forma atômica com
`INSERT ... ON CONFLICT DO UPDATE ... RETURNING`. Todos os processos leem o
mesmo total, que sobrevive a reinício e deploy; `/limites` mostra esse número
(e o consumo por etapa da tabela `consumo_api`). A janela de 30/min e as
estatísticas por minuto continuam no Redis ou na memória, porque só valem para
o minuto corrente.

## D158 — Versão do esquema, funil e revisão mais limpa

- **Versão do esquema:** o boot continua idempotente, mas agora registra a
  versão na tabela `schema_versao` (`app/migracoes.py`). A versão 1 é o esquema
  atual; mudanças novas entram em `MIGRACOES` com a próxima versão e rodam só
  as pendentes, em ordem. `/admin` mostra a versão. Ainda não substitui o
  criador de tabelas existente em `app/db.py`; a divisão completa de `main.py` e
  `db.py` por área fica para uma mudança própria, com a suíte rodando.
- **Funil:** `/admin/funil` mostra encontrados → revisados → confirmados como
  vazados → pedidos → pedidos enviados → removidos, com a taxa sobre o passo
  anterior e os contadores auxiliares (fila, oficiais, “não sei”, escada).
  Consulta só leitura, feita em `db.contar_funil()`.
- **Busca:** `/busca-web` mostra o saldo do dia ao lado do botão (usadas × limite
  do plano) e, durante a busca, o tempo previsto pelas consultas já concluídas.
- **Revisão:** os filtros ficam em `<details>` com a contagem de filtros ativos;
  o resumo só abre sozinho quando há filtro aplicado. Atalhos de teclado: `J`/`K`
  andam entre os cartões e `1`/`2`/`3` clicam a primeira, a segunda ou a terceira
  decisão do cartão em foco (ignorados dentro de campos de texto).
- **Admin:** o menu lateral e o menu do celular ficam em três grupos — Busca,
  Operação e Contas —, com o item novo Funil. O item “Painel admin” só fica ativo
  em `/admin`.
- **CI:** `.github/workflows/testes.yml` roda `python -m pytest tests` em todo
  push e pull request.
