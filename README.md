## Busca de imagens na web

A rota legada de Google Cloud Vision usa o recurso Web Detection para
procurar páginas públicas com imagens correspondentes. A imagem só é enviada
depois que a pessoa marca a confirmação no formulário; o aplicativo não a grava
no catálogo nem no disco durante essa busca. Consulte as
[informações de uso de dados do Vision](https://cloud.google.com/vision/docs/data-usage).

Para habilitar a busca:

1. Crie um projeto no Google Cloud, habilite a Vision API e configure faturamento.
   Consulte o [guia oficial de configuração](https://cloud.google.com/vision/docs/setup)
   e os [preços da API](https://cloud.google.com/vision/pricing).
2. Configure Application Default Credentials no ambiente em que o servidor roda.
   Para desenvolvimento local, use `gcloud auth application-default login` e
   `gcloud auth application-default set-quota-project ID_DO_PROJETO`. Em contêiner
   ou produção, forneça credenciais ao processo de forma segura e defina
   `GOOGLE_APPLICATION_CREDENTIALS` para o caminho dessas credenciais dentro do
   contêiner. Não versione chaves ou arquivos de credenciais.
3. A rota legada exige administrador e confirmação para cada busca; ela não é
   apresentada na página `/busca-web`.

Os resultados são páginas e imagens públicas que o serviço conseguiu indexar;
não garantem cobertura total nem identificam com certeza quem publicou.

As páginas internas exigem login. Mesmo assim, configure limites de uso antes de
disponibilizar o site publicamente para controlar custos de APIs externas.

## Provedores de busca

A página de busca usa dois provedores de texto, ambos com a mesma interface
(`search(query) -> list[Candidato]`):

- **SerpAPI (Google Search)** — continua com a chave
  `SERPAPI_API_KEY` e as consultas montadas a partir de arrobas, termos e sites.
- **TinyFish (web)** — `GET https://api.search.tinyfish.ai` com `X-API-Key`,
  `location=BR` e `language=pt`, chave em `TINYFISH_API_KEY`. Respeita 30
  requisições/minuto, repete em 429/5xx e avisa quando a cota diária acaba
  (HTTP 402). Consulte a
  [referência da API](https://docs.tinyfish.ai/search-api/reference.md).

Por padrão cada execução roda só os modelos **M1** (`@` com termo de vazamento)
e **M2** (nome-base + host aprovado), que são os que trazem resultado novo;
`CONSULTAS_MODELOS` (por exemplo `M1,M2,M3,M4,M5`) religa M3, M4 e M5 sem mudar
código. A página **Execuções** mostra o rendimento por modelo (consultas,
resultados e candidatos) somando as últimas execuções, para decidir com número
na mão.

Com `SERPAPI_API_KEY` configurada, cada execução faz também até
`BUSCA_IMAGEM_LIMITE` consultas de **Google Lens** (padrão 2; 0 desliga) usando
as miniaturas públicas das postagens do Instagram como referência. Só entram as
correspondências exatas — a mesma foto numa página; imagens apenas parecidas
(produto de loja, manequim) ficam de fora. Achar a própria imagem vale como
sinal de identidade, mas não soma nota: o resultado entra na fila única de
`/revisao` e a validação por imagem decide a faixa, mesmo quando o título não
repete o nome. Falha da Lens não derruba a busca por texto.

As variáveis `BRAVE_SEARCH_API_KEY`, `TINEYE_API_KEY`, `DATAFORSEO_LOGIN`,
`DATAFORSEO_PASSWORD` e `SEARXNG_BASE_URL` podem ser preparadas no `.env`, mas
configurá-las não ativa essas integrações. Google Cloud Vision continua
somente pela rota legada de administrador.

## Base de referência da criadora (V1)

O texto da busca reúne candidatos; a imagem é o que confirma que o resultado é
dela. A base de comparação fica na tabela `referencia_imagem` e guarda **só
hashes** (pHash, dHash e wHash) — nunca a foto, o quadro ou o vídeo que ela
envia. A exceção é a foto lida do perfil público: como ela já é pública, fica
também uma prévia de 96 px para a criadora reconhecer a base em `/revisao`
(D136). Cada imagem entra em cinco variações (original, espelhada, recorte
central e duas escalas) para resistir a espelhamento, recorte e
redimensionamento.

- A criadora adiciona em **Minha conta > Imagens**; o operador faz o mesmo no
  console, em **Base de referência**, e ainda pode ler até
  `REFERENCIA_AMOSTRA_PERFIL` imagens públicas do @ do Instagram já cadastrado.
- Nada é gravado sem o consentimento de imagem ativo. Revogar cancela os envios
  pendentes e apaga os hashes, deixando o comprovante em
  `consentimento_apagamento`.
- O upload é validado pelo conteúdo real (magic bytes), tem limite de tamanho e
  de pixels, e o EXIF é descartado antes do hash. Vídeos (MP4/MOV) têm limite de
  duração e de quadros e são processados em segundo plano; o temporário é
  apagado no fim, inclusive quando dá erro.
- O FFmpeg vem do pacote `imageio-ffmpeg`; não é preciso instalá-lo no sistema.
- Variáveis: `REFERENCIA_IMAGEM_MAX_BYTES`, `REFERENCIA_VIDEO_MAX_BYTES`,
  `REFERENCIA_MAX_PIXELES`, `REFERENCIA_VIDEO_MAX_SEGUNDOS`,
  `REFERENCIA_VIDEO_INTERVALO_SEGUNDOS`, `REFERENCIA_VIDEO_MAX_QUADROS`,
  `REFERENCIA_AMOSTRA_PERFIL`, `REFERENCIA_MAXIMO_POR_CRIADORA`,
  `REFERENCIA_ESCALAS` e `REFERENCIA_TMP_DIR` (veja o `.env.example`).

Para verificar no navegador: entre como a criadora, abra **Minha conta >
Imagens**, dê o consentimento em Autorização se ainda não houver, envie uma foto
e um vídeo curto e acompanhe “Suas imagens de referência”, os contadores de
fotos/vídeos/quadros e “Apagar tudo”. Como operador atribuído, o mesmo aparece
em `/operador?criadora_id=ID`, junto com o progresso dos envios.

## Imagens dos candidatos (V2)

Depois que o texto reúne os candidatos, o app pega a imagem pública de cada um
e compara com a base de referência. A imagem passa só pela memória: é validada
pelos magic bytes (JPEG, PNG e WebP), tem teto de tamanho (1 MB) e de pixels
contra bomba de descompressão, e o original é descartado. Ficam guardados apenas
os hashes, as dimensões, o estado e uma **prévia legível, inteira e sem corte**
(no máximo 800 px e 300 KB) para a revisão.

- Na fila de revisão o card pede a foto sozinho ao abrir a página; o botão
  “Tentar trazer a foto do site” só aparece para tentar de novo quando o site
  não publica imagem.
- Fontes, nesta ordem: a miniatura que o provedor já devolveu, a prévia da
  página (`og:image`, `twitter:image` ou `poster`) lida pelo coletor e, se o dono
  ligar `CANDIDATO_VIDEO_AMOSTRA`, um quadro de um trecho do vídeo de prévia
  (opção desligada por padrão; mostra custo de banda, tempo e processamento).
- O acesso passa pelo coletor (K0): SSRF, limite por domínio, disjuntor, teto por
  execução e auditoria em `coleta_log` sem conteúdo.
- A fila (`candidato_imagem_job`) roda com prioridade média, só com o coletor
  ligado e com consentimento de imagem ativo. Revogar o consentimento cancela a
  fila e apaga hashes e prévias das imagens.
- Sinal de conteúdo envolvendo menores interrompe aquele candidato: nada da
  imagem é guardado, o estado vira `ignorada_por_seguranca` e o operador recebe a
  orientação de denúncia. O texto público do site foi atualizado para dizer a
  verdade e **precisa de revisão jurídica antes de publicar**.
- Contadores no console do operador: imagens por origem e provedor, “sem
  imagem”, bloqueadas, erros, ignoradas por segurança e tempo médio.
- Variáveis: `CANDIDATO_IMAGEM_MAX_POR_EXECUCAO`,
  `CANDIDATO_IMAGEM_PREVIA_BYTES`, `CANDIDATO_VIDEO_AMOSTRA`,
  `CANDIDATO_VIDEO_MAX_MB`, `CANDIDATO_VIDEO_MAX_SEGUNDOS`,
  `COLETOR_IMAGEM_MAX_BYTES`, `COLETOR_IMAGEM_MAX_PIXELES` e
  `COLETOR_IMAGEM_TIMEOUT_SEGUNDOS` (veja o `.env.example`).

Para verificar no navegador: como operador atribuído, abra
`/operador?criadora_id=ID`, confira **Imagens dos candidatos** e clique em
**Coletar imagens pendentes**. Rode uma busca antes, com o coletor ligado, para
haver candidatos na fila.

## Contas, login e e-mail

Copie `.env.example` para `.env` na raiz do projeto e preencha as configurações
localmente. Não compartilhe nem versione o arquivo `.env`.

```bash
cp .env.example .env
```

- `ADMIN_USERNAME` define o login inicial do administrador (padrão
  `Gustavo.souza`).
- Defina `ADMIN_EMAIL` e `ADMIN_INITIAL_PASSWORD` para criar a conta de admin no
  primeiro início do aplicativo. Use a senha desejada somente no `.env`; senhas
  são armazenadas no banco como hashes Argon2. A conta existente não é
  sobrescrita em inicializações posteriores.
- O cadastro público cria uma conta e solicita nome público e arroba. Com
  `EMAIL_VERIFICATION_REQUIRED=false`, ela é ativada na hora. Nome e arroba são
  autodeclarados.
- Administradores podem criar contas em `/usuarios`, definindo uma senha
  inicial a ser comunicada ao usuário por um meio seguro. A mesma configuração
  de confirmação de e-mail vale para os dois tipos de cadastro.
- Apenas administradores acessam a lista de usuários e podem conceder ou retirar
  a permissão de administrador de outras contas. Todos podem pesquisar e
  validar seus próprios resultados; somente administradores podem selecionar
  outra conta. A configuração global de termos e sites é restrita a admins.
- Na lista, administradores podem editar ou excluir qualquer conta, inclusive a
  própria, desde que permaneça ao menos um administrador. Alterar e-mail ou
  senha encerra as sessões; um novo e-mail exige confirmação quando configurada.
  A exclusão remove fotos, candidatos e demais dados da conta. Registros de
  outras contas criados pelo usuário excluído são preservados e passam a
  apontar para seus respectivos donos. Falhas ao apagar arquivos são informadas.
- A conta inicial definida no ambiente só é criada quando não há administrador;
  excluir ou renomeá-la não a recria enquanto houver outro administrador.
- Ao iniciar esta versão, perfis antigos de criadoras sem conta vinculada são
  removidos junto com seus sites e conteúdos. Arquivos compartilhados com
  perfis vinculados são preservados; falhas na remoção de arquivos são
  registradas no log. Contas e seus dados vinculados não são apagados.
- Fotos de busca ficam em armazenamento privado, separadas dos arquivos
  públicos do catálogo. `USER_SEARCH_MEDIA_DIR` pode apontar para uma pasta
  persistente; por padrão, o app usa `fotos_busca` ao lado de `MEDIA_DIR`.
- Configure `SMTP_USER` e `SMTP_PASSWORD` com uma senha de app do Gmail, além
  de `SMTP_FROM` se o remetente precisar ser diferente. Nunca coloque a senha
  SMTP no código ou no chat.
- `APP_BASE_URL` determina o domínio usado nos links de confirmação,
  recuperação e dos avisos por e-mail (a fila de revisão e o acompanhamento).
  Para uso somente no computador local, mantenha `http://localhost:8000`. Em
  rede local ou produção, configure o endereço que os usuários realmente
  conseguem acessar; sem a variável, o app registra um aviso no log ao iniciar e
  os e-mails apontam para o endereço local.
- `WHATSAPP_EQUIPE` é o contato da equipe nos botões de suporte da home, da
  conta e do acompanhamento. Aceita o link completo (`https://wa.me/...`) ou só
  o número com DDI; sem a variável, usa o número atual.
- `APP_NOME` define o nome do produto no título das páginas, no cabeçalho, no
  rodapé da landing e nos avisos de saída para sites externos. Sem a variável,
  o app usa **Monitoramento**.
- A marca em arquivo (favicon e as duas versões do escudo) fica em
  `app/static/img` e é gerada a partir dos tokens de cor com
  `python -m scripts.gerar_marca`, então um tom novo no `tema.css` se propaga
  para ela. Na tela, o favicon acompanha o tema escolhido; no automático, ele
  segue a preferência do sistema.
- E-mail, PDF e impressão são sempre do tema claro, mesmo com o tema escuro
  ligado: e-mail e PDF usam `app/core/paleta.py` para converter os tokens em
  cor literal, e a impressão herda o claro por `@media print`.
- Em produção, use HTTPS e defina `COOKIE_SECURE=true`.

Por enquanto, `EMAIL_VERIFICATION_REQUIRED=false` deixa o cadastro e o login
sem confirmação de e-mail, sem remover os fluxos de confirmação. Quando o SMTP
estiver pronto, altere para `EMAIL_VERIFICATION_REQUIRED=true` no `.env` e
reinicie o serviço para exigir confirmação e envio de e-mail no cadastro. A tela
de login também permite recuperar a senha por e-mail quando o SMTP estiver
configurado. A página inicial permanece pública; catálogo, comparações, buscas,
arquivos e demais rotas exigem sessão autenticada. Cada formulário de alteração
envia proteção CSRF.

Para iniciar ou atualizar o serviço:

```bash
docker compose up --build -d
```

## Render e PostgreSQL

O aplicativo **exige PostgreSQL**: sem `DATABASE_URL` ele não inicia (a flag
`APP_TESTES_SQLITE` existe apenas para a suíte de testes). Para o Render, crie
um PostgreSQL e configure `DATABASE_URL` nas variáveis do serviço Web com a URL
interna fornecida pelo Render. O app cria/atualiza as tabelas ao iniciar. Não
use a URL externa do banco entre serviços hospedados no Render.

Para levar os dados locais ao banco PostgreSQL:

1. Faça backup de `data/catalogo.db` e de `media/oficiais`.
2. Crie o PostgreSQL no Render e use a URL do banco em `DATABASE_URL` no
   terminal local, sem colocá-la no repositório ou enviá-la pelo chat.
3. Na raiz do projeto, execute
   `python -m scripts.migrar_sqlite_para_postgres`. Por padrão, o script lê
   `data/catalogo.db`; use `SQLITE_PATH` para outro caminho. O destino deve
   estar    vazio: a migração se recusa a misturar dados e copia criadoras,
   conteúdos, hashes, páginas oficiais, perfis, fotos de busca, sites oficiais
   pessoais, relatos, usuários, tokens, sessões e configurações.
4. Configure `MEDIA_DIR` para um disco persistente e copie `media/oficiais`
   para a pasta correspondente. Configure `USER_SEARCH_MEDIA_DIR` em uma pasta
   privada no mesmo disco; para migrar fotos existentes, defina
   `USER_SEARCH_SOURCE_DIR` (padrão `media/fotos_busca`) e
   `USER_SEARCH_TARGET_DIR` ao executar o script de migração. O banco guarda
   referências aos nomes; o PostgreSQL não armazena as imagens.
5. Configure as demais variáveis do serviço, incluindo `APP_BASE_URL` com a
   URL pública HTTPS e `COOKIE_SECURE=true`, e valide o site antes de alterar
   seu endereço de uso.

O armazenamento local efêmero do serviço Web não é adequado para imagens que
precisam sobreviver a uma implantação ou reinicialização. O disco persistente
do Render pode exigir um plano pago e deve ser configurado separadamente do
PostgreSQL. Consulte a [documentação de discos persistentes do Render](https://render.com/docs/disks)
e a [documentação de PostgreSQL do Render](https://render.com/docs/postgresql).

## Testes com SerpApi

A página `/busca-web` (no menu **Mais**, no topo do celular) pesquisa o perfil do próprio usuário ou, para
administradores, o usuário selecionado. Os resultados podem ser marcados como
site oficial, ocultados localmente com “Não sou eu” ou registrados como
relatos de possível vazamento. Os relatos armazenam URL, data do registro,
título, origem, resumo e outros dados retornados pela API; não são uma
verificação automática do conteúdo.

A página usa somente APIs de texto. Na SerpApi o endpoint é a **Google Search
API** (`engine=google`), que devolve os resultados orgânicos da busca web do
Google — título, link, trecho e, quando disponível, miniatura. Não há consulta
por imagem nem upload de foto: a busca combina nome e arroba com os termos e
sites configurados e pode executar mais de uma consulta.

Para configurar a chave, crie um arquivo `.env` na raiz do projeto (ele está no
`.gitignore`) e adicione:

```env
SERPAPI_API_KEY=sua_chave_serpapi
TINYFISH_API_KEY=sua_chave_tinyfish
```

Recrie o contêiner para carregar a variável:

```bash
docker compose up --build -d
```

A chave é usada somente no servidor. Nunca a cole no HTML, em formulários ou no
repositório. Cada consulta pode consumir créditos; confira o
[plano e os limites atuais da SerpApi](https://serpapi.com/pricing).

Não há limite mensal de consultas por usuário. A autenticação impede acesso
anônimo, mas qualquer usuário cadastrado pode consumir as APIs; proteja também
a chave e monitore os custos.

## Fluxo de busca e revisão

1. Em `/busca-web`, o administrador escolhe a criadora, o provedor (SerpAPI ou
   TinyFish), os termos, os sites e o limite de consultas por execução
   (padrão 12, salvo em `app_settings`).
2. Ao iniciar, o servidor consulta **primeiro** o perfil público do Instagram
   (respeitando o cache de 24 h), salva as postagens e extrai da bio os outros
   arrobas citados, gravando-os em `arroba_descoberto`. Se o Instagram falhar
   ou estiver bloqueado, a execução registra o motivo em `busca_execucao` e
   continua apenas com o arroba informado.
3. As consultas combinam cada arroba com os termos e com `site:` dos domínios
   configurados. A execução roda em segundo plano (`BackgroundTasks`), com
   status consultável na própria página, e é registrada em `busca_execucao`
   (provedor, termos, status, erro do Instagram, resumo).
4. Resultados são normalizados (URL sem parâmetros de rastreio, domínio em
   minúsculas), deduplicados e pontuados por regras: arroba no título/URL,
   domínio de vazamento, palavras suspeitas; perfis oficiais da criadora,
   páginas de busca e espelhos de perfil são descartados. A nota, os motivos e
   a classificação (`provavel_vazamento`, `oficial`, `falso_positivo`,
   `indefinido`) ficam em `search_candidates`. Só entram na fila candidatos com
   nota a partir de `PONTUACAO_LIMIAR_REVISAO` (padrão 30).
5. `/revisao` (a antiga Valida, que agora redireciona para cá) lista os
   candidatos na ordem sugerida — primeiro páginas que podem ser suas e ainda
   não estão cadastradas, depois nome com imagem parecida e por último só o
   nome —, com os motivos em texto simples, um card por `chave_grupo` e filtros
   de provedor, site, nota, data e ordem (também há “Maior nota” e “Mais
   recentes”). Os filtros ficam recolhidos atrás de **Filtros (N ativos)** e só
   abrem sozinhos quando há filtro aplicado. Com o cartão em foco, **J** e **K**
   andam entre os cartões e **1**, **2** e **3** escolhem a primeira, a segunda ou
   a terceira decisão. As ações são
   **Vazado** (`leaked`), **Minha página** (`official`), **Outra pessoa**
   (`not_me`) e **Não sei** (`unsure`), com desfazer por 8 segundos. O painel `/` mostra os contadores da criadora e o
   botão "Revisar N novos". Rodar a busca de novo atualiza `ultima_vez_em` e
   não apaga o status de revisão já dado.
6. A comparação de imagens por pHash continua no código, mas desligada por
   `COMPARACAO_IMAGEM_ATIVA=false`: nesse modo nenhuma miniatura é baixada,
   processada ou comparada e a SerpAPI também usa a pontuação por regras.

### Cadastro de perfis e confirmação da conta

Em `/onboarding` (passo 1) e em **Meus dados** (`/configuracoes/perfis`) cada
plataforma preenchida passa por uma confirmação antes de ser salva: o
formulário consulta o perfil público e abre um modal com foto, nome, @, bio e
link, perguntando **“Essa é a sua conta?”**. Só depois de responder “Sim” o
arroba é gravado; “Não” devolve o foco ao campo para corrigir.

A consulta usa a fonte pública de cada plataforma: Instagram pela SerpApi;
TikTok pelo oEmbed; Bluesky pela API pública do AT Protocol; X, YouTube,
Snapchat, Telegram, Linktree, Twitch e Kick pelas meta tags Open Graph da
página do perfil. Facebook, OnlyFans, Privacy, Fansly e Threads não entregam
dados do perfil sem login ou chave: aí o mesmo modal mostra a plataforma, o @
e o link digitados e avisa que a conferência é manual. Falha de rede, limite ou
SerpApi sem chave também cai na confirmação manual, para não travar o
cadastro. Sem JavaScript o formulário continua enviando direto.

O cadastro feito pelo admin em `/usuarios` segue o mesmo caminho: pede só
usuário, e-mail, nome público e senha inicial, sem o @ do Instagram. No
primeiro acesso a conta é levada ao `/onboarding`, como quem se cadastra, para
confirmar os perfis e as demais etapas antes de usar o painel.

### Entrar com Google

O login com Google é opcional e só aparece quando `GOOGLE_CLIENT_ID` e
`GOOGLE_CLIENT_SECRET` estão definidos. O botão **Continuar com Google** fica
em `/login` e em `/cadastro`; a conta nova nasce sem senha, com o e-mail já
confirmado pelo Google, e cai no `/onboarding` como qualquer cadastro. Quem já
tem conta com senha continua entrando por ela: na primeira vez com o Google, a
tela pede a senha atual uma vez e só então liga as duas formas. Admin e
operador também podem usar o Google.

O app pede só `openid email profile`, confere `email_verified` e guarda apenas
o identificador da conta Google (`sub`) e o e-mail, na tabela
`identidade_externa`; o token do Google não é armazenado. Para configurar:
Google Cloud > tela de consentimento OAuth > Credenciais > ID do cliente OAuth
(tipo "Aplicativo da Web"), com o retorno `APP_BASE_URL` +
`/auth/google/callback`. Enquanto o app estiver em "Testing", só os e-mails de
teste conseguem entrar.

### Avisos e histórico

Em **Configurações > Perfis** a criadora liga e desliga, separadamente, o
aviso a cada varredura com novidade e os resumos diário e semanal. O e-mail
leva só a contagem, o domínio e o título dos três de maior nota e o link da
fila de revisão — sem trecho, imagem ou URL do site, e o link exige login e
não carrega dados. O envio é por SMTP (`SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`,
`SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_TLS`, `SMTP_SSL`), então serve para Brevo,
Resend, Postmark, SES, Mailgun ou servidor próprio; sem SMTP os avisos ficam
na fila. Para o Brevo: `smtp-relay.brevo.com`, porta 587 (ou 465 com SSL),
usuário = login SMTP e senha = chave SMTP (não a API key).

`/linha-do-tempo` mostra cada link em quatro etapas (detectado, revisado,
enviado, removido), os perfis monitorados e os indicadores: sites
reincidentes, tempo médio até a remoção e taxa de remoção. As exportações
**CSV** e **PDF** levam só metadados, para a criadora levar ao advogado.

### Admin e operação

Só existem os papéis **admin** e **cliente**; não há revisor separado. Todas
as telas abaixo exigem admin e respondem 403 a uma conta cliente:

- `/admin` — resumo, atalhos, **sinais de abuso**, últimas ações sensíveis e a
  versão do esquema do banco. O menu lateral admin fica em três grupos: **Busca**,
  **Operação** e **Contas**.
- `/admin/funil` — o funil inteiro, do resultado guardado até o link removido:
  encontrados, revisados, confirmados como vazados, pedidos de remoção, pedidos
  enviados e removidos, com a taxa de cada passo sobre o anterior.
- `/limites` — saldo do SerpApi e monitoramento do TinyFish: buscas do dia,
  registros recentes e a janela de 30/min. Fica no menu **Admin**, no topo do
  celular, e não gasta
  busca nenhuma ao consultar.
- `/admin/uso` — buscas por criadora e por dia, falhas por tipo, uso do
  limite global de 30/min (pico e última hora) e consumo por etapa do cadastro
  (SerpApi, TinyFish Search e TinyFish Fetch). Nenhum preço é inventado.
- `/admin/planos` — tabela `plano_limite` editável: perfis monitorados, buscas
  por dia e frequência mínima. Gratuito (5/4/24 h) já vale; Pro (20/12/6 h)
  está preparado, sem cobrança. O plano de cada conta é trocado na mesma tela.
- `/admin/modelos` — modelos de pedido em português e inglês, com o arquivo
  padrão como fallback e botão de restaurar; a tela repete o aviso de revisão
  pelo advogado.
- `/admin/auditoria` — verificação, exportação, exclusão, domínios, contatos,
  modelos e planos, com filtro por ação e purga após 12 meses.

Domínios (`/dominios`), contatos de abuso (`/contatos-abuso`) e usuários
(`/usuarios`) continuam nas telas de operação já existentes. Os sinais de
abuso são **só alerta**: 5+ falhas de login, 3+ buscas com erro, perfis
criados/removidos em sequência, volume acima do dobro do plano e 3+ exclusões
em 24 h não bloqueiam nem apagam nada sozinhos.

Em **Configurações > Minha conta** (`/configuracoes/conta`) a criadora vê o
que será apagado (candidatos, perfis, variações, execuções, pedidos e fotos) e
exclui a conta com senha + a palavra `EXCLUIR`. A exclusão revoga sessões,
remove arquivos e **anonimiza a auditoria, que fica por 12 meses**
(`RETENCAO_AUDITORIA_DIAS=365`) e depois é purgada. Backups do provedor seguem
a rotação contratada fora do app.

Segurança: Argon2 e senha mínima de 12 caracteres; sessões de 14 dias
guardadas só como hash, revogadas no logout e na troca de senha/e-mail;
bloqueio de login após 5 falhas em 15 minutos por usuário/IP; cookie
`HttpOnly`, `SameSite=Lax` e `Secure` com `COOKIE_SECURE=1`; CSP, `DENY` de
frame, `nosniff`, `Referrer-Policy`, `Permissions-Policy`, COOP e HSTS com
cookie seguro; `no-store` nas páginas autenticadas. Segredos só em variáveis
de ambiente (`.env` fica fora do Git).

### Remoção e acompanhamento

Cada link confirmado na fila tem o botão **Remover**, que abre
`/remocao/novo`: o texto do pedido já vem com nome, arroba, links e descrição,
com botão de copiar. Os modelos ficam em `app/modelos_remocao/pt.txt` e
`en.txt`, editáveis também em `/admin/modelos`, e a tela avisa **"Modelo a ser
revisado por advogado"**;
o app não cita base legal. Um pedido pode cobrir vários links do mesmo site.

O contato de abuso de cada site (e-mail, formulário, observação) é cadastrado
pelo admin em **Operação > Contatos** — nada é inventado pelo código. Sem
contato, a criadora vê "cadastre o contato deste site" e ainda pode copiar o
texto. O atalho para o formulário oficial do Google (remoção de informações
pessoais) fica na mesma tela, separado do pedido ao site.

Em `/remocao` ficam os pedidos com status **A enviar**, **Enviado**,
**Aguardando**, **Removido** ou **Recusado**, com data e anotação. Cada mudança
grava um evento no histórico e atualiza a situação dos links no painel (em
remoção/removido). Ao marcar como enviado, o pedido agenda uma checagem para
daqui a N dias (`REMOCAO_DIAS_CHECAGEM`, depois
`app_settings.remocao_dias_checagem`, padrão 7). **Checar agora** consulta o
buscador pelo link, nunca abre a página do site, e, se a URL não aparecer,
apenas sugere marcar como removido.

Na mesma tela, **Quem pode agir sobre este site** mostra a cadeia
Site → CDN → Hospedagem → Registrador. A identificação usa só DNS (A/AAAA e NS)
e RDAP (bootstrap oficial da IANA): nada de HTTP, download ou abertura da página
do link. A CDN é reconhecida por regras em `app/core/cdn_regras.yaml`
(nameservers e faixas de IP publicadas pelo provedor; hoje Cloudflare, com a
lista pronta para crescer). O RDAP do domínio traz registrador e contato de
abuso; sem CDN, o RDAP do IP traz a rede dona do endereço como hospedagem
provável. Cada camada mostra nome, contato, origem do dado e o botão **Gerar
texto para esta camada** (o mesmo modelo do pedido, com uma linha dizendo a quem
vai). Contato cadastrado em **Operação > Contatos** tem prioridade sobre o RDAP
e, quando divergem, os dois aparecem; o que veio do RDAP fica marcado como
**não verificado**. Camada sem contato mostra "cadastre o contato".

Depois que a CDN responde, o campo **Hospedagem informada pela CDN** passa a
valer como hospedagem (origem "informado pela CDN", com data). A consulta fica
em cache por `CADEIA_DIAS_CACHE` dias (padrão 7) e o botão **Atualizar** repete
DNS/RDAP na hora; falha de DNS ou RDAP não bloqueia a tela. O histórico grava
uma linha só quando CDN, hospedagem, registrador ou IP mudam. Limite de
consultas RDAP por minuto em `CADEIA_RDAP_POR_MINUTO` (padrão 20); com
`CADEIA_CONSULTA_AUTOMATICA=0` a primeira consulta só acontece no botão.

**Escada de escalonamento.** Embaixo da cadeia, a tela Remover lista os degraus
na ordem da fase — dia 0: site, hospedagem (só quando o RDAP/5B sabe quem
hospeda), Google e Bing; dia 4: reenvio à hospedagem de origem e agente DMCA;
dia 8: registrador, índices/agregadores e Telegram (só se houver link `t.me`);
e reincidência no domínio fica como acompanhamento. Tudo isso, com os prazos,
está em `app/core/escada_regras.yaml` (ajustar o número de dias lá muda o app
inteiro; `limiar_dominio` é o N de links pendentes que sugere ação no domínio e
`checagens_por_dia` limita as consultas da rotina).

O app **não envia nada**: cada degrau traz o destino, o prazo, o texto (modelos
em `app/modelos_remocao/camadas/`, marcados "modelo a ser revisado por
advogado") e os botões **Ainda está no ar** / **Já saiu**. O texto só é gerado
depois da **declaração de titularidade**: um checkbox obrigatório que grava
`declaracao_em` e `declaracao_usuario` na ação (data/hora e usuário, sem IP) e
um evento no histórico; sem ele, nada é gerado. Nenhuma requisição
HTTP vai ao site: a presença é medida pelo buscador, como na Fase 5. A rotina
diária do `scheduler` confere os degraus ativos, grava `checagem_resultado` e,
quando a URL some da busca, apenas sugere "removido" — quem confirma é a
criadora. Se o prazo vence e o link continua, a tela mostra **Tarefas de hoje**
com o texto do próximo degrau; nada muda de status sozinho. Um mesmo grupo de
degraus é criado uma única vez (`UNIQUE (pedido_id, degrau, url)`), um grupo de
cada vez.

Cada camada tem o seu status (`a_enviar`, `enviado`, `aguardando`, `removido`,
`recusado`, mais `sem_resposta` e `nao_aplicavel`); só transições válidas são
aceitas and cada mudança grava evento e auditoria. Em `/remocao` ficam as
tarefas de todos os pedidos, os contadores por domínio, a sugestão de ação no
domínio e a tabela de métricas (tempo médio até a remoção por camada e taxa de
aceitação de Google/Bing). **Baixar CSV** (`/remocao-metricas.csv`) sai só com
metadados: domínio, camada, degrau, status, datas e dias até a remoção — sem
URL, título, trecho ou destinatário.

### Monitor de reupload e domínios reincidentes (fase 5D)

Depois que um link é marcado como **removido**, a Fase 5D vigia se o mesmo
conteúdo reaparece em outro link, álbum ou domínio. Tudo é feito com metadados
que a busca já devolveu — título, trecho, URL, domínio, número de arquivos e
tamanho extraídos por regex ("25 files", "25 arquivos", "2.63 GB"). Nesta
fase, o monitor de reupload **não baixa mídia nem compara imagem ou hash** (a
comparação de imagem dos resultados é o V2/V3). A única coisa que o app faz no
site novo é uma checagem de resposta (HEAD) para confirmar que o link está no
ar: link que sumiu não vira alerta.

As regras ficam em `app/core/reupload_regras.yaml` (similaridade de título,
palavras genéricas, tolerância de tamanho, 8 semanas de vigilância semanal,
limite de consultas por rodada, N ocasiões para reincidência e o degrau em que
a reincidência entra, por padrão o dia 4). A similaridade usa `difflib` do
próprio Python: o projeto não instala `pg_trgm` nem exige privilégio de
extensão no PostgreSQL.

- `impressao_candidato` guarda título normalizado, tokens, tipo de página
  (`album`, `pasta`, `arquivo`, `pagina`), nº de arquivos, tamanho, domínio e
  nome-base casado. É gerada ao salvar e ao atualizar o candidato.
- `detectar_reuploads(execucao_id)` roda no fim de cada busca: compara os
  candidatos **novos daquela execução** com os itens da **mesma criadora** que
  tenham uma `acao_remocao` com status `removido` — item só marcado como “É
  meu” ainda não saiu do ar, então não serve de origem. Mesmo título + mesmos
  arquivos + outro domínio é confiança **alta**; título diferente com mesmos
  arquivos e tamanho é **média**; título só de palavras genéricas ou sem o
  nome/variação da criadora não gera alerta. Um alerta por álbum (debounce por
  `chave_grupo` ou nome-base + arquivos + tamanho).
- `possivel_reupload` é a fila da criadora, com nível, nota, motivos e status
  (`novo`, `confirmado`, `descartado`, `nao_sei`). Na tela **Revisão** o cartão
  se chama "Parecido com um item que você confirmou" — sem nota nem grau de
  confiança, com comparação lado a lado só de metadados e os botões **É
  reupload**, **Não é** e **Não sei**.
- **É reupload** cria um pedido novo com anotação `reincidência` e já abre a
  ação no degrau configurado (dia 4), não no dia 0; o candidato vira `leaked` e
  entra na escada 5C. O contador **Possíveis reuploads** aparece no painel.
- `vigilancia` nasce quando uma ação vira `removido` (8 semanas, semanal) e
  reconsulta os modelos M1/M2 do `consulta_log` que acharam o item. Cada
  consulta grava `vigilancia_consulta`; provedor sem cota/chave é **pulado com
  aviso** e os demais seguem. Ao fim do prazo o status vira `encerrada` e nada
  mais é enfileirado. Com Redis, a vigilância usa a mesma fila das buscas; sem
  Redis, o scheduler roda a consulta no ciclo diário.
- `dominio_suspeito.n_reuploads` (global) e `dominio_reincidencia` (por
  criadora) alimentam o selo **domínio reincidente** na revisão, na escada e
  nas sugestões de ação do domínio. As métricas de `/remocao` somam taxa de
  reaparição por domínio e por hospedagem, dias entre remoção e reaparição,
  reuploads confirmados e cota gasta por provedor.
- Os avisos usam a caixa de saída e as preferências da Fase 6 (`email_scan`),
  sem canal novo; o e-mail leva só domínio, título e a contagem de possíveis
  reuploads — nunca trecho ou imagem.

Testes da fase: `python -m pytest tests/test_reupload.py`.

### Representação da criadora (fase R)

A criadora continua dona da palavra final. Ela cadastra os perfis, assina o
contrato de representação e decide “é meu / não é / não sei”. O operador faz o
resto **em nome dela**, dentro do que a autorização cobre, e tudo fica
registrado.

- **Papéis**: `admin`, `operador` e `cliente` (a criadora). O admin define o
  papel em `/usuarios` e atribui operador ↔ criadora em `/admin/atribuicoes`.
  O operador só vê e age nas criadoras atribuídas; a criadora só vê o dela.
- **Contrato**: `/autorizacao` cria a autorização com escopos, perfis, modos de
  aprovação, versão e referência. O PDF assinado vai para a pasta privada
  (`CONTRATOS_DIR`, fora de `/static`) e só é baixado por rota autenticada. O
  app não escreve texto jurídico nem integra assinatura eletrônica.
- **Aviso de ciência**: antes de ativar, a criadora marca que sabe que os avisos
  levam o nome dela e podem ser repassados ao operador do site e a terceiros.
- **Escopos**: monitoramento, avisos ao site e à hospedagem, perfis falsos,
  desindexação (Google/Bing), denúncias (redes/Telegram), ações de domínio,
  envio em nome da empresa do operador e contato com advogado/terceiros.
- **Modos por escopo**: baixo impacto começa `automatico_no_escopo`; médio,
  `aprovar_lote`; maior impacto (domínio, empresa do operador, advogado,
  terceiros), `aprovar_cada_item`. Tudo editável por escopo.
- **Trava de envio**: o operador só registra envio com autorização `ativa` na
  vigência, escopo que cobre a camada, ao menos um perfil ativo coberto (e o
  perfil da ação, quando houver) e a mídia marcada “é meu”. As ações de maior
  impacto ficam retidas até a aprovação explícita da criadora em “Precisa de
  você”. A própria criadora continua podendo registrar o envio que ela mesma
  fez; a trava vale para o envio em nome dela.
- **Registro do envio**: cada envio grava ator (operador), `em_nome_de`,
  `autorizacao_id`, versão do contrato, camada, canal e resultado, na ação e na
  auditoria.
- **Suspender/revogar**: em um toque, com motivo opcional. O efeito é imediato,
  a fila ainda não enviada vira `nao_aplicavel`, o histórico fica e o operador
  recebe um aviso. Revogada não volta atrás.
- **Pedir ação**: em qualquer item, a criadora registra um pedido avulso com
  data e autor. Não vira autorização permanente. O operador responde no
  console.
- **“Não sei”**: a decisão continua da criadora; o operador pode pré-triar e
  sugerir, nunca decidir. O item fica na fila com o histórico e a pergunta
  aparece no console.
- **Precisa de você**: caixa curta com confirmar perfis, decidir mídia, aprovar
  ações de maior impacto e responder o operador.
- **Lembrete de perfis**: padrão de 30 dias (`LEMBRETE_PERFIS_DIAS` ou
  `lembrete_perfis_dias` em `app_settings`). A criadora confirma; sem
  confirmação o operador é avisado, nada é bloqueado. A conferência manual do
  operador grava data, como e quem — não existe código na bio.
- **Transparência**: `/linha-do-tempo` mostra o que foi feito, quando, para quem
  e o resultado; contadores de encontrados, em andamento, removidos e
  reaparecidos; a autorização tem sua própria linha do tempo e exportação CSV só
  de metadados.
- **Auditoria append-only**: `auditoria_evento` não aceita UPDATE nem DELETE
  (gatilho no banco). A rotina de boot só limpa tentativas de login antigas. A
  única alteração aceita é anonimizar o vínculo do ator na exclusão de conta
  (D52), preservando ação, data e alvo.
- **Retenção**: ativo + 12 meses (`RETENCAO_CONTRATO_MESES`). Antes de apagar o
  PDF, o app exporta os metadados para `CONTRATOS_DIR/exportacoes`; a trilha
  continua.

Fora da fase: cobrança, texto jurídico, envio automático e assinatura eletrônica
integrada. O coletor (K0) lê o texto público das páginas — títulos, contagens e
datas — e, para o V2, baixa imagens públicas dos resultados só na memória, para
comparar com a base de referência; não guarda fotos nem vídeos dos sites, não
entra em áreas fechadas e não contorna login, paywall ou captcha; o acesso é
ligado pelo operador e respeita o robots.txt. **Texto provisório: revisar com
advogado antes de publicar.**

### Domínios suspeitos (revisão humana)

A lista de domínios usada pela pontuação e pelas consultas M2 fica na tabela
`dominio_suspeito` (status `observado`, `sugerido`, `aprovado` ou `rejeitado`).
Todo domínio que aparece numa busca vira `observado`; `sugerido` é o que passou
do limiar de sinais; `aprovado` e `rejeitado` são decisões humanas. Só domínios
`aprovado` contam: a pontuação soma o sinal de vazamento e as consultas
`{nome_base} videos {host}` usam os aprovados dos tipos `hospedagem_arquivos` e
`indice_albuns`. A lista é global e não expõe qual criadora viu cada domínio.

Ao fim de cada execução, `avaliar_dominios` mede sinais objetivos nos
resultados daquela execução — nome-base/arroba da criadora no título ou URL,
termos de vazamento no título/trecho e padrão de hospedagem de arquivos
(`/a/<id>`, `/album/`, `/albums/`, `/f/<id>`, "files", "MB", "GB") — e registra
em `dominio_execucao`. Toda aparição entra na lista, mesmo sem sinal; o domínio
só vira `sugerido` quando passa do limite e aparece em pelo menos 2 execuções
distintas (ou 2 criadoras distintas), **nunca** é aprovado automaticamente.
Nada é visitado ou baixado: usamos só os metadados que o buscador devolveu.

O administrador revisa em `/dominios`, que abre em **Vistos nas buscas** com
todos os domínios já encontrados (buscas antigas entram no boot seguinte,
reconstruídas a partir dos candidatos salvos), com motivos, contagens e
`exemplo_url`, e pode aprovar ou rejeitar qualquer um deles, escolhendo o tipo
ao aprovar. O seed inicial fica em
`app/core/dominios_seed.yaml` (não no código) e as plataformas que nunca devem
ser sugeridas em `dominio_ignorado`. Quando um candidato marcado na revisão é
`leaked`, o domínio soma `n_confirmados`; `not_me`/`official` somam `n_falsos`
(desfazer subtrai de volta);
um domínio aprovado com mais falsos que confirmados após 10 revisões recebe
`observacao = "revisar"` (nada é removido).

Ajustes por variável de ambiente, todos opcionais: `DOMINIOS_LIMIAR_SUGESTAO`
(padrão 50), `DOMINIOS_MIN_EXECUCOES` (2), `DOMINIOS_MIN_CRIADORAS` (2),
`DOMINIOS_LIMITE_REVISOES` (10), `DOMINIOS_TERMOS_VAZAMENTO`,
`DOMINIOS_PADROES_HOSPEDAGEM`, `DOMINIOS_IGNORADOS`, `DOMINIOS_SEED_ARQUIVO`.

Para administradores, ao carregar a página, o uso do mês, a cota e as consultas restantes são
consultados automaticamente; o botão **Atualizar saldo** repete a consulta pela
[Account API](https://serpapi.com/account-api). Essa é uma chamada HTTP separada
da busca, mas a SerpApi informa que a Account API é gratuita e não consome a
cota mensal. O botão só aparece quando `SERPAPI_API_KEY` está configurada; sem
uma conta e chave SerpApi, não há saldo que o site possa consultar.

Fotos e sites oficiais podem ser adicionados em `/perfil-busca`. Referências
antigas já vinculadas a contas continuam disponíveis para comparação na análise.

## Testes com APIs do Instagram

As rotas legadas de Instagram usam a mesma `SERPAPI_API_KEY`, são restritas a
administradores e não aparecem na página `/busca-web`. Elas mantêm duas
consultas independentes:

- **Instagram Profile API** recebe o nome de usuário (sem precisar do `@`) e
  mostra dados de perfil e publicações retornados pela SerpApi.
- **Instagram Popular API** recebe uma palavra-chave e mostra posts populares
  relacionados.

Cada envio exige confirmação para encaminhar o usuário ou palavra-chave à
SerpApi. A página exibe somente resultados retornados pela API; não acessa
perfis privados nem garante cobertura completa. A paginação por `next_page_token`
ainda não está implementada.

Consulte a documentação da
[Instagram Profile API](https://serpapi.com/instagram-profile-api) e da
[Instagram Popular API](https://serpapi.com/instagram-popular-api). As consultas
podem consumir créditos da mesma conta SerpApi configurada para a página anterior.
### Busca de vazamentos

Em `/busca-web` (SerpApi), o card "Busca de vazamentos" combina nome e arroba da criadora com termos (ex.: vazado, leaked, naked) e sites (ex.: erome.com) editáveis, agrupados com `OR` em 1 a 3 consultas (1 crédito cada, só a primeira página). O custo é exibido antes de rodar. O período (dia, semana, mês, ano) é opcional; o padrão é "Qualquer data". Os resultados seguem para a fila de revisão.

### Posts oficiais do Instagram

A rota legada de importação de posts oficiais do Instagram percorre páginas do
perfil e guarda os hashes das miniaturas como referência.

### Análise dos dados

`/analise` (só admin) resume, por criadora, candidatos por status e nível de semelhança, falta de hash/referências, domínios mais frequentes e alertas de calibração (ex.: vazados confirmados caindo em "Diferentes"). Serve para acompanhar a qualidade da busca sem acessar o banco.

A busca de vazamentos roda em segundo plano (o plano gratuito do Render é lento e a requisição poderia expirar): o card mostra "em andamento", atualiza sozinho e exibe o resumo final ou o erro. Ao lado do botão **Buscar**, a página mostra quantas buscas restam hoje; durante a busca, mostra as consultas concluídas e o tempo previsto a partir da velocidade medida até ali.

## Banco, migração e testes

O schema é criado/atualizado no início do app (`db.iniciar_banco`), sem
Alembic: `CREATE TABLE IF NOT EXISTS` e `ALTER TABLE ... ADD COLUMN`
idempotentes, tanto para as tabelas novas (`busca_execucao`,
`arroba_descoberto`) quanto para as colunas novas de `search_candidates`
(`nota`, `motivos_json`, `classificacao`, `execucao_id`, `url_normalizada`,
`dominio`, `primeira_vez_em`, `ultima_vez_em`, `resposta_bruta_json`,
`novo_para_criadora`). Nenhum dado é apagado.

A versão aplicada fica na tabela `schema_versao` (hoje a versão 1 é o esquema
atual) e é mostrada em `/admin`. Mudanças novas entram em `MIGRACOES`, em
`app/migracoes.py`, com a próxima versão e uma função; o boot aplica só as
pendentes, em ordem, e registra cada uma. Nunca renumere uma versão publicada.

Para levar um banco SQLite antigo ao PostgreSQL:

```bash
DATABASE_URL='postgresql://...' python -m scripts.migrar_sqlite_para_postgres
```

## Escaneamento agendado (fase 3)

Cada criadora agenda uma busca diária ou semanal (padrão: **semanal**) em
Configurações > Perfis, com horário de Brasília, além do botão **Escanear
agora**. O site só enfileira; quem executa é um worker separado (RQ + Redis) e
quem dispara os horários vencidos é o scheduler.

```bash
docker compose up --build -d
```

Sobem quatro serviços: `web`, `redis`, `worker` (`python -m app.worker`) e
`scheduler` (`python -m app.scheduler`). Fora do compose, rode os três processos
apontando para o mesmo banco e o mesmo Redis.

- `REDIS_URL` — fila (no compose, `redis://redis:6379/0`). Sem Redis (ou com
  ele fora do ar), a busca agendada e o botão **Escanear agora** rodam no
  próprio processo do site, em segundo plano, como a busca da página web; o
  worker separado só é usado quando a fila responde.
- `TINYFISH_REQUISICOES_POR_MINUTO` (padrão 30) — teto **global** de consultas
  ao TinyFish, compartilhado por todas as criadoras. A janela deslizante fica
  no Redis, então continua valendo com web, worker e scheduler separados.
- `TINYFISH_REQUISICOES_POR_DIA` (padrão 12000) — teto **diário** (UTC) de
  buscas ao TinyFish, também global: ao atingir o número, o app para de chamar
  a API até a virada do dia, em vez de descobrir o esgotamento pelo HTTP 402.
- `TINYFISH_FETCH_URLS_POR_MINUTO` (padrão 150) — teto global de URLs lidas
  pelo TinyFish Fetch por minuto. O Fetch conta URLs, não chamadas: um lote com
  10 URLs consome 10.
- `TINYFISH_FETCH_URLS_POR_DIA` (padrão 1000) — teto diário de URLs do Fetch
  (horário de Brasília). Ao atingir, a descoberta de contas avisa e o cadastro
  segue sem travar.
- `BUSCAS_POR_DIA_LIMITE` (padrão 4) — limite diário por criadora.
  `app_settings.buscas_por_dia_limite` sobrescreve sem reiniciar.
- `AGENDAMENTO_INTERVALO_SEGUNDOS` (padrão 30) — de quanto em quanto tempo o
  scheduler procura horários vencidos.

Estados de cada execução: **na fila**, **rodando**, **concluída**, **concluída
com avisos** e **falhou**. A falha guarda o motivo: `sem_creditos` (HTTP 402),
`limite_provedor` (HTTP 429), `instagram_bloqueado`, `configuracao`,
`interrompida` (container caiu no meio) e `fila` (Redis indisponível).
Configurações > Histórico mostra data, provedor, nº de buscas, novos, duração e
erro de cada execução.

Reiniciar o container não duplica nada: o horário é reservado no banco antes de
enfileirar, e o worker só assume a linha que ainda está em "na fila". Uma
execução presa por mais de `EXECUCAO_ABANDONADA_MINUTOS` (padrão 90) é fechada
como interrompida para não bloquear a conta.

Para rodar os testes (o `conftest.py` liga um SQLite temporário só na suíte):

```bash
pip install -r requirements.txt pytest
python -m pytest tests/test_pontuacao.py tests/test_valida.py tests/test_busca_web.py
python -m pytest tests
```

O arquivo `.github/workflows/testes.yml` roda `python -m pytest tests` no GitHub
Actions a cada push e em cada pull request.

## Validação por imagem, rosto e revisão com imagem (V3 a V5)

O texto da busca reúne; a imagem decide. O V3 compara os hashes dos candidatos
com a base de referência, exige concordância de pelo menos dois tipos de hash e
coloca cada resultado numa faixa: `validado`, `duvida`, `improvavel` ou
`sem_imagem`. Texto sozinho nunca valida, e rosto sozinho nunca autoriza aviso:
vai para a revisão humana. O **modo sombra** nasce ligado — as faixas são
calculadas e mostradas, mas nada age sozinho. Quando a imagem confirma, a
criadora ainda confirma “É meu” antes de qualquer aviso (opção B do card V3).

- `avaliacao_candidato` guarda as notas, a faixa, a explicação, a referência que
  mais pesou, a decisão da máquina e a decisão humana, com autor e datas.
- `rejeicao_hash` guarda só hashes de resultados confirmados como de outra
  pessoa com o mesmo nome; os parecidos são arquivados.
- `hash_vazado_confirmado` guarda só hashes de vazamentos confirmados.
- A amostra de auditoria sorteia 5% por semana para o operador conferir a
  máquina, e a tela de calibração mostra distribuição, precisão, cobertura,
  matriz máquina x humano e simulação de limites.

Reconhecimento facial (V4): modelo aberto local (ArcFace ONNX), só com o
consentimento de biometria ativo. Os embeddings da criadora ficam cifrados em
`referencia_rosto` (`ROSTO_CHAVE`); os embeddings dos candidatos são calculados
na memória, comparados e descartados — o banco guarda apenas a nota, o número de
rostos e a data. Revogar apaga tudo e deixa comprovante; o botão “Apagar meus
dados faciais” está na revisão, em “Reconhecimento facial”. O modelo e `onnxruntime`/`numpy` não
vêm no repositório: sem `ROSTO_MODELO_ONNX`, o motor se declara indisponível.
Confira a licença comercial dos pesos antes de ligar em produção. Isto não é
aconselhamento jurídico: dado biométrico deve ser validado com advogado (LGPD).

Revisão com imagem (V5): a criadora trabalha numa tela só, `/revisao`. O que a
imagem deixou em `duvida` ou `sem_imagem` entra na mesma fila, misturado na
ordem sugerida e mesmo com a nota de texto abaixo do corte, com o selo da
imagem, a prévia legível, “É meu”, “É outra pessoa com o mesmo nome”, “Não sei”
e desfazer por 5 segundos. `validado` fica recolhido em “O que já identificamos
para você”, com “Contestar”; `improvavel` não aparece. `/revisao/imagem` e `/operador/imagens` só
redirecionam para a fila: a revisão com imagem é a fila única de `/revisao`.
Nada aqui mostra a imagem em tamanho original: só a prévia de até 800 px
guardada no V2 e o link para o site original, sempre com toque registrado.
