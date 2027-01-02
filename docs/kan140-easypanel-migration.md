# KAN-140 - Migracao de gestao da Evolution QA

## Operador de migracao: integracao das provas de QA

KAN-162 encerrada: ensaio 208b aprovado, seis timers e tres dispatchers
restaurados automaticamente. Nao reproduzir o recibo nem usar o manifesto
desse ensaio para cortar dados. O restore.py instalado depois dele tem pin
fe63b71c2fbaa46bd9fca64ebafc5094c8dc9c739259f3f7fe0f22db262b8529.
Retorno isolado do backup externo aprovado em 146,766s, incluindo reinicio
de Compose, sessao, Redis e PostgreSQL. Nao equivale a rollback da rota real.

O bind de migration_bindings exige exclusao preexistente. Liga o operador
aos coletores de silencio, backend, publicacao e retirada de rota, e as
provas de continuidade dos volumes. Nao cria uma janela nem inicia deploy.
Nunca ligar as respostas, recusar ligacoes ou enviar teste pelo telefone
pessoal. Verificar tambem o worker e a configuracao do app fora do container.

O supervisor do PC deve reservar um canal SSH autenticado sem PTY, com
descritores dedicados. A VPS envia uma linha JSON com nonce aleatorio,
host, domain_id, evolution_id e expected_instance_ids_sha256. O observador
externo valida a identidade e usa a chave somente em memoria, sem escrever
credenciais, logs ou corpos HTTP no canal. Uma resposta JSON por linha,
ate 4096 bytes em 55s, sem retry. O relogio do PC nao determina frescor.
Atribuicao exige revalidar o backend, banco, container e silencio depois.
Recusa TLS no IP ou alias nao substitui a verificacao das regras carregadas.

Ensaio de ida e volta: bind_rehearsal exige o lock compartilhado ja adquirido,
hash das instancias anterior ao corte e um observador para DOIS desafios
independentes (Compose e Swarm recuperado). roundtrip.json registra cinco
etapas, com recibo vinculado a janela e politica. Nao reutilizar esse arquivo.
O supervisor revalida a geracao 3, volumes, saude, silencio, rota restaurada
e Compose desativado. O recibo maintenance_released=false nao libera timers.
Testes: roundtrip_integration_test simula I/O com controladores reais;
route_roundtrip_native_test usa Traefik real com backends sinteticos no CI.
Nenhum desses testes altera o projeto QA no EasyPanel.

A retomada apos reversao requer o modo explicito Roundtrip e manifesto
QA_ROUNDTRIP_GENERATION_3 com identidade carregada (LOADED_IDENTITY) ou
aprovacao especifica approved_listener_scope=QA_ROUNDTRIP_GENERATION_3 para
o listener existente (integridade do script carregado NAO comprovada, janela
sem sinais ou desligamento, identidade e ociosidade verificadas), hashes
da rota, instancia e fonte devolvida. Execute continua restrito ao ensaio
sem troca de dados. O factory supervisionado cria o operador sob a trava do
PREP; nao reutilizar o manifesto, boot, journals ou provas de uma janela antiga.
Antes de cada start comparar recibo, PREP, writers, volumes, rota e silencio.
Os testes roundtrip_release_test usam transportes simulados, nao sao aceite da VPS.

Antes do corte: validar a identidade carregada do listener, preparar um novo
pacote supervisionado com factory e exclusao por fase na janela atual,
verificar a rota nativa efetivamente carregada, ensaiar reversao completa e
revisar os pins do novo pacote. Falha apos publicacao exige manter bloqueios
e verificar a contencao dos escritores; nao reativar volumes antigos, repetir
mutacoes ambiguas, liberar a manutencao ou considerar o rollback concluido.

## KAN-162: confirmar a etapa ExecStartPost da recuperacao

No ensaio do #206, a retomada parou em restore-job-root-missing na
confirmacao do sexto timer. O journal mostra kan133-recover em execucao
nessa janela, mas o recibo nao identifica o PID. Em ciclos reais seguintes
observamos MainPID=0 e ControlPID ativo durante activating/start-post.

Somente na retomada de kan133-recover ja autorizada, descartar essa
observacao e exigir uma nova leitura ociosa. A prova correlaciona o
ControlPID com o ExecStartPost exato de restore-recover.py, o MainPID
quando visto, o job, a invocacao, o boot e o disparo do timer. A janela
de conclusao usa a entrada em inatividade: o processo principal pode
ter terminado antes da amostra. Exigir sucesso e duas leituras estaveis.
Nao repetir comandos, nao estender o prazo, nao liberar um processo
desconhecido e nao aceitar recuperacao manual como ensaio aprovado.

## KAN-162: inventario de processos durante a pausa

No ensaio apos o PR 194, os seis timers pararam, mas a abertura inicial
de /proc/<pid>/stat falhou com FileNotFoundError antes da pausa do host.
Somente se lstat tambem confirmar a ausencia do diretorio desse PID,
descartar todo o inventario parcial. O ensaio 195 chegou a evo-intent,
mas duas enumeracoes consecutivas perderam processos antes do primeiro
stat. Limitar a oito enumeracoes no total dentro dos mesmos cinco segundos.
No ensaio 197b a leitura de exe falhou depois do primeiro stat. Em qualquer
etapa de leitura, ENOENT ou ESRCH exige confirmar por lstat que o diretorio
do PID desapareceu antes de reiniciar a enumeracao inteira. A ausencia do
link exe por si so nao basta. Exigir uma leitura completa.
Diretorio ainda presente, erro de permissao, reutilizacao de PID ou
esgotamento dos limites bloqueiam a operacao. Nao repetir comandos
de manutencao. A recuperacao manual dos timers nao aprova o ensaio;
preservar o journal e reconciliar antes de qualquer nova tentativa.

## KAN-162: pausa conjunta dos timers do aplicativo

Na tentativa 192, os quatro servicos de frequencia curta iniciaram entre
0,70 e 0,73 segundo antes do recibo de falha, depois da pausa do backup.
Isso comprova concorrencia, nao a causa da excecao perdida. O PR193 preserva
o diagnostico em novas execucoes.

O operador agora grava em uma unica revisao as intencoes de todos os timers
do aplicativo originalmente ativos. Fora da lock emite um unico pedido de
parada, sem incluir servicos, cron, APT, WhatsApp ou billing. Isso elimina
as gravacoes e leituras entre pedidos de parada, mas nao torna o systemd
atomico. Um erro ou resultado parcial mantem todas as intencoes sem confirmacao:
conferir cada unidade contra a origem antes de qualquer reconciliacao manual.
Nao repetir o comando. A confirmacao requer observar cada timer inativo;
a drenagem, a prova de ociosidade e a retomada individual permanecem obrigatorias.
Essa alteracao nao autoriza reutilizar o journal da tentativa anterior.

## Reteste PREP e diagnostico - 14/12/2026

O PR192 foi mergeado e a biblioteca completa, com protocolo2, foi instalada
em diretorio imutavel separado. Preflight real passou em5.514s (103 fontes,
seis timers,16 unidades de jobs). A unica Execute interrompeu em40.235s no PREP:
backup.timer com stop confirmado e monitor.timer com intencao persistida, mas
ainda ativo. Nao houve pausa do host, guardas ou corte. O aceite NAO passou.

Reconciliacao manual revisada restaurou somente o timer de backup. Observadores
independentes confirmaram os nove estados originais, tres servicos saudaveis
e bot/webhook/worker/chamadas desligados. O journal PREP e o recibo da falha
permanecem preservados; nao apagar, adotar, repetir a transacao ou converter
a reconciliacao em resultado de ensaio aprovado. KAN162 continua bloqueando140.

A causa original foi descartada pelo `from None` do adapter. O boundary agora
preserva a cadeia interna e retorna apenas tipos exatos aprovados, tres codigos
literais de diagnostico e ate oito localizacoes autenticadas por excecao, no
maximo seis excecoes. Mensagens, argumentos, nomes de classes desconhecidas,
credenciais, locals e argv nunca sao serializados. O codigo externo e o tracking
permanecem iguais; nenhuma gate, agenda, tentativa ou restauracao foi flexibilizada.

Esse ajuste corrige a perda diagnostica, NAO identifica retrospectivamente a
causa nem comprova a manutencao. Uma coleta posterior somente leitura observou
uma mudanca de fila entre leituras, mas isso nao prova a excecao original.
Antes de novo ensaio, revisar a causa, o estado duravel e a reconciliacao da
transacao anterior; exigir bundle atualizado/revisado e nova janela exclusiva.
Os launchers e a biblioteca anteriores permanecem imutaveis e nao recebem overlays.

## KAN-162: preparacao antes da manutencao - 14/12/2026

A observacao de 11/12 encontrou `bootstrap-queued-job` durante a construcao:
os seis timers ainda estavam ativos e quatro deles disparam a cada minuto.
A janela humana exclusiva nao interrompe o systemd. Nao repetir o executor
antigo, ignorar a fila, alterar frequencias ou afirmar que uma pausa ocorreu.

O caminho versionado agora e `maintenance_entry.run_environment(env, mode=...)`.
Os componentes exigem o mesmo protocolo PREP2 antes de construir bindings ou
parar timers. Isso detecta overlays antigos/incompletos, nao substitui pins e
revisao dos bytes. Reempacotar todas as dependencias modificadas; nao reaproveitar
os launchers privados189/191 nem apenas sobrepor os oito modulos antigos.
O modo padrao `Preflight` apenas observa. `Execute` exige confirmacao booleana
de uma NOVA janela exclusiva e bindings root sob supervisor externo; chama
`Environment.execute()`, nao o antigo `build().run()` isolado.

1. `Environment.prepare()` captura estados reais dos seis timers e de cron/APT,
   boot, owner, pins e escopo. A captura separa agendamento de ociosidade:
   `ProductionRead.capture()` pode observar trabalho existente; `read()` continua
   exigindo ociosidade e nao foi flexibilizado para as gates de manutencao.
2. `Preparation` registra original, intent e confirmacao em
   `/etc/clicaepede/kan140/scheduler-preparation.json`, root0600, com CAS,
   fsync e diretorio privado. A backup.lock so cobre escritas curtas do journal.
   Cada CAS autentica elegibilidade antes/depois de adquirir a lock; gates de
   arquivo usam uma autorizacao local de ate5s, vinculada ao nonce/pins/manifesto,
   thread, caminho fixo e epoca da lock. Ela expira no finally, antes do unlock,
   e nunca autoriza STOP, drenagem, Fence ou corte de dados. Cada acao seguinte
   volta a exigir a checagem completa; timeout apos publicar e ambiguo, nao retry.
   STOP dos seis timers e espera por jobs acontecem FORA dessa lock, uma tentativa
   por unidade. Nunca parar servicos ou cancelar jobs. Falha ambigua interrompe.
3. Trabalho existente precisa de atribuicao por fontes/unidade, executavel/hash,
   argv, UID, cgroup, ancestrais e fila real. O contexto PREP nao e SuccessProof
   nem autorizacao de corte. Comandos conhecidos do app fora da admissao sao
   rejeitados mesmo em cgroup estrangeiro; prune/APT/atores desconhecidos bloqueiam.
4. Somente apos drenagem e leitura estrita, `Prepared` referencia os bytes/revisao
   do journal. Essa dataclass nao autoriza nada sozinha: cada uso autentica o
   registro persistido e os pins/boot/owner, sem rebasing dos estados originais.
5. O preflight estrito e o build exigem essa prova; depois vem a pausa do host e
   `Fence.arm_prepared()`. Schema2 preserva a referencia PREP e os flags originais
   na guarda, Exclusion e TwoPhaseRelease. A fotografia atual toda inativa nao
   substitui a origem. O caminho schema1 legado fica separado.
6. Apos conclusao independente e remocao carregada das duas guardas, retomam apenas
   os originalmente ativos, fora da lock. O final compara os nove dispatchers
   com o original duravel. Billing, WhatsApp e respostas a chamadas ficam OFF.

`maintenance_attempted` e marcado antes do primeiro STOP PREP, mesmo se build ou
exercise.run nao forem alcancados. Journal iniciado ou tentativa parcial exige
reconciliacao manual. O boundary versionado retorna erro redigido e locais de
codigo, nunca mensagens/payloads/credenciais. Nao adota journals, repete mutacoes,
apaga evidencias ou improvisa recuperacao. O journal PREP preparado permanece
imutavel; os journals de host/release e o recibo final provam a retomada.

Os testes combinados verificam os controladores reais sobre I/O explicitamente
sintetico: fila entre captura e STOP, drenagem fora da lock, originais inativos,
tamper e restauracao dos nove dispatchers. CI tambem testa o CAS root0600 em
diretorio temporario Linux. Isso NAO substitui o ensaio real na VPS com fontes
mergeadas/pins revisados, nova janela e verificacao final independente. Nenhum
novo teste na VPS, envio WhatsApp ou aceite de migracao e implicito neste PR.

## Retomada integrada dos agendamentos - 11/12/2026

Nota historica: a sequencia desta secao foi substituida pelo PREP da KAN-162 acima.

PR189 esta mergeado; a biblioteca exata de 25 fontes foi instalada separadamente
e os oito mounts foram preparados. Nao repetir instalacao/staging como substituto
do ensaio. Ainda nao houve migracao, publicacao de ownership ou Compose ativo.

Os componentes operacionais agora estao compostos em `operational_schedule`:

- `Readers`: fontes root autenticadas, binarios, diretorios, processos, locks,
  filas, identidades de executaveis e supervisor real, sem efeitos no import.
- `Classifier`: atribui jobs ao timer originalmente ativo e autorizado pelo
  progresso da mesma transacao; verifica unidade/script, argv, executavel/hash,
  UID, cgroup e cadeia completa de descendencia. Fila sem PID exige correlacao
  exata do job no systemd. Nomes de unidade/cgroup sozinhos nao autorizam trabalho.
- `BootstrapReadCheck`: valida origem, janela/contrato, pins, observacoes frescas
  e progresso ordenado da retomada. Observa tambem os seis servicos do aplicativo,
  nao apenas APT/cron. Nao reentra nos journals protegidos nem no Exclusion.
- `Environment`: liga esses leitores ao backup.lock verdadeiro, HostScheduling,
  seis SystemdTimers, stores root/CAS, proxy realmente carregado, NativeProbe,
  conclusao independente e MaintenanceExercise. Nao fornece um caminho de corte.

### Sequencia e limites

O chamador deve autenticar o PanelClient por loopback, fornecer manifesto revisado,
janela humana exclusiva e GNU timeout externo de exatamente 1800 segundos. Segredos
ficam em memoria/stdin; nao usar argv/env, repositorio ou recibos para credenciais.

KAN-162: o ensaio 199 atingiu 880 s durante a retomada, com 4/9 unidades
restauradas. Apenas para MAINTENANCE_EXERCISE_NO_DATA_CUT com fixture e
janela exclusiva, usar um prazo monotonicamente fixo de 1780 s desde a
entrada do operador, supervisor GNU de 1800 s e cliente SSH de 1815 s.
Os 20 s finais do supervisor sao para finalizar e gravar o recibo.
Exigir pelo menos 1500 s restantes na admissao e antes do primeiro efeito
(900 s para a fase protegida e 600 s estimados para liberar e restaurar).
Essa reserva e um criterio de entrada, nao uma garantia de duracao: nao
interromper a liberacao por trocar de fase nem renovar o prazo a cada etapa.
Os limites individuais de comandos, o corte de dados e a transferencia de
volumes nao mudam. Em caso de interrupcao, conferir os journals e estados reais;
nao repetir comandos ambiguos.

`Environment.preflight()` e somente leitura: nao adquire backup.lock, cria diretorios
ou inicia/para servicos. O login/logout administrativo do chamador e um efeito de
autenticacao separado. `Environment.build()` usa brevemente a lock para preparar
o diretorio privado de journal e construir os adaptadores com gates verdadeiros.
`build()` nao e um ensaio nem para a Evolution. `exercise.run()` e explicito,
single-use e requer a janela aprovada; nao chamar por import, cron ou deploy.

O ensaio pausa cron e os dois timers APT, arma guardas DENY-ONLY pertencentes ao
nonce e pausa os seis timers do aplicativo. Criacao E remocao de guardas aguardam
convergencia de routers/middleware exatos carregados, com limite e sem repetir
escrita ambigua. Uma frame final deve provar as duas guardas ausentes antes de
liberar a lock e restaurar agendamentos. Nao altera dados, rotas canonicas,
controller, dominios, ownership, numero pareado ou configuracoes do bot.

Iniciar timers somente FORA da backup.lock e apenas se estavam ativos originalmente.
Nunca habilitar unidades nem iniciar billing/WhatsApp. O progresso exige prefixo
ordenado, intent da proxima unidade, original persistido igual ao original em
memoria e estagios consistentes; `released` com intent pendente e invalido.

Jobs Persistent autorizados podem executar e terminar fora da lock. Apos conclusao
comprovada e remocao das duas guardas, jobs do aplicativo, devidamente atribuidos,
podem ser observados durante checkpoints do journal. Esses checkpoints NAO sao
uma promessa de intervalo sem jobs. APT e escritores desconhecidos continuam
proibidos sob a lock; antes do commit nao ha excecao de trabalho agendado.

APT possui perfis separados para ExecStartPre (`apt-helper wait-online`) e o script
`apt.systemd.daily update/install`. As raizes devem ser UID0. Descendentes APT
podem usar somente o UID nao interativo `_apt` aprovado no manifesto, com mapeamento
NSS revalidado; a excecao nao se aplica a raizes nem a jobs do aplicativo.
Prune nunca e admitido. Mudanca de fonte/binario, ator nao explicado ou resultado
ambiguo bloqueia e preserva journals para reconciliacao, sem replay/limpeza.

O helper de shutdown existente continua sendo ator explicitamente confiavel sob
o contrato que exclui comprometimento root/daemon. Boot/PID/start/argv/cgroup,
MainPID e hash do FD executavel devem conferir. Bytes/integridade do script ja
carregado continuam UNPROVEN; nao reiniciar o helper para esconder essa limitacao.

### Prova de conclusao

`Completion` compara IDs e FullSpec dos tres servicos originais, fixture ainda
desabilitada, source inline exato, rotas/guards estaticos e sessao aberta com
webhook/respostas a chamadas desligados. Versao de servico e task podem mudar em
um backup normal, mas identidade/especificacao nao. A prova e vinculada ao nonce,
Verification completa, scope NO_DATA_CUT e pins; o recibo duravel e lido por um
leitor root independente, valido tambem fora da lock. Nao ligar esse leitor ao
JsonJournal.read protegido, que requer a lock e causaria um ciclo na retomada.

Esta conclusao NAO comprova integridade profunda dos dados nem migracao. Bot,
worker e respostas a chamadas devem continuar OFF; nenhum envio/QR/logout do
WhatsApp faz parte do ensaio. O app na Vercel e o Supabase permanecem inalterados.

### Validacao desta entrega

Testes combinados executam Scheduling, Bootstrap, Classifier, HostScheduling,
Fence, Exclusion e TwoPhaseRelease sobre transportes/persistencia explicitamente
sinteticos. Cobrem execucao/filas legitimamente retomadas, drenagem fora da lock,
job surgindo no checkpoint, mudanca de PID do cron, atores estrangeiros, prune e
rejeicao sem replay. Os testes sao descobertos pelo CI existente, sem nova agenda.

Uma pre-checagem REAL do Environment concluiu em 11/12: 67 fontes, seis timers e
16 unidades de jobs observadas, fixture desabilitada e bot/chamadas pausados.
Nao houve arming/pausa/corte. A saida e `observed`, `approval=false`; esse resultado
nao substitui o ensaio completo com nova janela e revisao do executor congelado.
Nao mover a KAN-140 para Teste/Done por testes sinteticos ou por esse preflight.

## Retomada operacional e correcoes de dominio - 07/12/2026

PR188 foi mergeado em97594c7b5fb38b171fdf8b20018b56c820d2e614. A biblioteca
completa de21fontes foi instalada em diretorio versionado separado, bundle
f47102be825fce3f885720e7c8072b4ba30dc2f54e313fe764693ecdf5ba36e6.
Nao repetir essa instalacao. Ainda nao houve corte, publicacao de ownership,
ativacao do Compose real nem remocao dos seletores legados.

A leitura do backend realmente instalado identificou comportamento nao expresso
na API publica: createDomain substitui o id solicitado por outro UUID. A fonte
backend.js foi vinculada ao SHA256
cb444f926aff132d827710b564d2a2f68bd839553c39f57cf34e088cb70b37da.
O caminho inspecionado registra dados e gera configuracao do proxy; nao deploya
workloads. Esta observacao estatica so vale para a imagem/fonte exatas.

native_routing agora usa journal schema2 com inventario completo e duravel.
Preparacao e tentativa POST sao estados distintos. Rejeicao conhecida antes
do POST bloqueia adocao futura: um dominio identico surgido por outro escritor
nao pode virar propriedade do migrador durante a recuperacao. Apos uma tentativa,
somente uma adicao exatamente igual ao payload, exceto id, pode ser adotada;
todos os registros anteriores precisam continuar iguais. O id real e persistido
e nao pode ser substituido por outro na reconstrucao. Journals schema1 continuam
restritos ao id fixo anterior. Nenhum POST ambiguo e repetido automaticamente.

deleteDomain remove a linha antes de regenerar o proxy. Por isso a ausencia no
inventario nao basta para declarar rollback: Routing exige proxy_cleanup(domain)
com evidencia independente de ausencia na configuracao gerada E carregada.
Callback ausente, falso ou erro conserva intents e bloqueia restored=True.
Reconciliar a leitura depois de corrigir o proxy; nao repetir o DELETE ambiguo.

operational_proxy implementa esse coletor de leitura: compara backend/imagem
instalados, dominio efetivo, rotas HTTP/HTTPS, alias ligado ao container certo e
os quatro access guards preservados. ProxyFiles aceita somente os dois arquivos
fixos do proxy, root0644; recusa escrita/exclusao e caminhos alternativos.
DockerLoadedConfig consulta a API interna do Traefik pelo endereco de rede do
container inspecionado, sem publicar a API ou retornar seu payload a logs/Jira.
verify_removed exige ausencia no inventario, arquivo gerado E proxy carregado,
com controller desabilitado e releituras. Estado de health cambiante nao pode
ser ignorado; apenas logs rolantes de health ficam fora da identidade estavel.
O Traefik acrescenta metadados observability; aceitar somente a forma exata
observada e testada, sem descartar campos arbitrarios da configuracao.

operational_proofs fornece callbacks de leitura para a composicao real:
gate anterior ao deploy, API local401/200 ligada aos IDs PostgreSQL, origem das
migracoes da imagem, ownership/health/rede/aliases e prova publica posterior ao
corte. Collectors externos continuam obrigatorios; um dict tipado ou lambdaTrue
nao e evidencia de producao. O cliente publico deve estar fora da VPS e validar
TLS, redirect, identidade do backend e guards, sem expor chave ou dados pessoais.

operational_release implementa retomada em duas fases: commit dos resultados e
remocao CAS somente dos guards pertencentes a transacao sob backup.lock; depois
soltar a lock ANTES de iniciar timers originalmente ativos. Jobs Persistent
podem terminar sem ficar bloqueados pela mesma lock. Espera governada por prazo
monotonic de ate120s por checkpoint, nao apenas vinte polls curtos. Interrupcao
ou resultado de start ambiguo exige reconciliacao manual; nao habilitar unidades
nem retomar WhatsApp. O journal de manutencao e preservado.

### KAN-162: janela e retomada do host no ensaio sem corte

Antes de PREP, consultar os proximos disparos de motd-news, fwupd-refresh,
sysstat-summary e logrotate. Se algum ocorrer nos proximos 1800s, aguardar
fora da transacao, sem interromper o timer. Nao colocar sysstat-collect
nessa lista: o ciclo observado e de 600s. Se a fila mostrar apenas o start
em execucao dessa coleta, exigir unidade oneshot original, sem override,
resultado de sucesso e fim dentro da observacao. Somente entao refazer a
leitura completa uma vez e exigir fila vazia, mesmo boot, sem atualizadores,
locks nem shutdown. Nao filtrar a fila, dormir sob lock ou repetir efeitos.

No ensaio supervisionado o host usa ate 300s no total, limitado ao prazo
monotonico original do operador. Cada checkpoint tem no maximo 120s;
o start compartilha o prazo do respectivo intent. A janela nao se renova
por polling. Sem prazo externo de ensaio permanece o limite total de 120s.
O caminho nominal com tres unidades inclui 72 validacoes de politica e
dez provas independentes. O teste com 3s por validacao e 2s por prova
consome 236s simulados; nao e medicao de desempenho nem aceite na VPS.

Na retomada dos timers do app, um monitor ja confirmado pode disparar
durante a confirmacao de outro. Somente no registro de retomada sob lock,
apos a liberacao das rotas, uma leitura inconsistente de um servico
autorizado permite refazer o inventario uma vez. Preservar IDs dos jobs,
owner, boot, escopo e prazo. Nao repetir START, escrita ou transacao.
Se uma raiz observada terminar antes da nova leitura, exigir prova de
conclusao do mesmo oneshot (PID, job, invocacao, timer e sucesso).
Conflitos de identidade, atores estranhos, segunda leitura inconsistente
ou falta de prova exigem reconciliacao. Um intent sem confirmacao nao
indica que o comando falhou: conferir o estado real antes de recuperar.

Na retomada do host, os monitores kan133 e kan135 ja estao ativos.
Antes do inventario, fora de backup.lock, eles compartilham ate quatro
segundos para terminar, dentro do prazo da leitura. Sob lock nao ha espera.
Uma raiz que sai durante a leitura de /proc exige nova observacao completa
e prova terminal do mesmo job. Nao ignorar erros genericos de leitura.

Este ensaio exige ausencia de managed, ownership.json e lifecycle.json no
preflight e na prova de conclusao. Assim, o monitor kan133 usa o caminho
sem owner de runtime_observation(). O inventario captura o binario aberto,
UID e parentesco do filho Docker antes que ele termine. Somente as consultas
de collect() com executavel aprovado e pai autenticado sao aceitas nesse
caminho. Comandos do modo gerenciado nao estao autorizados por esta regra.

Inspecao real encontrou tambem cron de docker image prune e builder prune.
Eles precisam integrar a politica de exclusao e a retomada documentada; os seis
timers da biblioteca sozinhos nao abrangem todos os escritores do daemon.
O helper particular de exclusao desses jobs ainda nao e um gate aprovado.

O ensaio offsite de04/12 PASS incluiu retorno de dados recentes,37tabelas,
1262linhas,1instancia/1sessao e cleanup. E historico: renovar backup/restore
quando a janela final for executada. Nao substitui ensaio operacional isolado de
reversao painel/dominio antes de retomar escritores antigos, nem aceite de UI.

Em07/12 os tres Swarm originais estavam saudaveis, sessao open, worker/webhook
desligados. A pedido do usuario, rejectCall=false e msgCall vazio tambem foram
confirmados na instancia; bot pausado nao desativa essas configuracoes sozinho.
Preservar esses valores durante copia/reinicio. Nao regenerar QR ou enviar
mensagens sem combinar um teste separado. App segue na Vercel, Supabase intacto.
Checklist permanece9/19 Em andamento. Testes sinteticos nao concluem a tarefa.

## Leitor autenticado e inventario sem mutacoes

PR187 mergeado em6b34e75c1b32b942f1ff3eb7588f204a732a8545. Biblioteca de19blobs
instalada isoladamente, bundlea2912297aaf7b3a9cbe3f699455e55693ec43d064fbf785f46e1d482c9a2a284,
sem ponteiro ativo/arming/restart. Nao repetir instalacao ou o restore186 como
substituto de integracao dos novos adaptadores.

UnitFiles completa o trusted_file_reader de ProductionRead: caminhos fixos,
Linux/root, fd-walk nonsymlink de todos os parents, root:root, nlink1, limite de
bytes e duas leituras independentes com verificacao de dados/metadados/bindings.
Unidades e drop-ins aceitam apenas0600/0644; configs continuam EXATAMENTE0600.
O inventario real mostrou as oito unidades KAN133 em0600 e as KAN135 em0644.
Nao usar chmod para forcar compatibilidade ou tornar arquivos privados publicos.
O modo efetivamente lido faz parte da assinatura; drift de modo ainda bloqueia.

maintenance_inventory.collect usa ProductionRead somente para duas leituras
iguais, rejeita jobs ativos/pendentes e observa os seis timers mais WhatsApp.
Nao chama stop/start, nao aprova pins e sempre informa cutover_authorized=false
e external_writer_exclusion_proven=false. Inventario nao e aprovacao TOFU.

As verificacoes monotonic entre syscalls do leitor nao cancelam I/O bloqueante.
Executar o inventario completo em processo com supervisao externa e prazo total,
nao apenas timeout de socket/thread. A mesma regra continua pendente para o
rascunho agregado HostReadiness, que segue fora da entrega e nao foi corrigido
pela criacao deste inventario menor. Nao promover aquele rascunho como gate.

Testes nativos usam exclusivamente unidades/configs temporarias; systemctl e
exclusao externa nessas fixtures continuam simulados. Prova operacional exige
leitura real supervisionada separada, sem publicar dados ou credenciais.
Reader de producao nao aceita raiz de filesystem configuravel.

Ainda faltam politica/manifesto de escritores exclusivos, aprovar pins por fonte
independente, armar/ensaiar a protecao e concluir corte e aceites UI/dominio/
persistencia/rollback. KAN1409/19 Em andamento; bot permanece desligado.

## Protecao de manutencao: preparacao dos adaptadores

O PR186 ja foi aplicado: restore.py canonico651074c e ensaio offsite real
PASS138.276s,37tabelas/1262linhas,1instancia/1sessao; cleanup completo e bot OFF.
Esta nova etapa nao repete a instalacao nem corta a stack. Acrescenta a transacao
de manutencao com adaptadores separados. A auditoria agregada de readiness fica
para uma etapa separada, com supervisao do prazo total das chamadas bloqueantes.
Nenhum relatorio, arquivo presente ou typed proof pode virar REQUIRED_GATES.

Fence registra intents duraveis antes de cada mudanca, recusa adocao/replay de
transacao interrompida e usa um guard DENY-ONLY separado para a API administrativa
HTTP/HTTPS. Nao modifica as rotas/access guards existentes nem o dominio Evolution.
Nonce de owner atribui a resposta418 ao guard desta transacao; pedido com desafio
novo evita reutilizar uma observacao anterior. NativeProbe usa GET fixo sem
credenciais/proxy/redirect, TLS verificado e processo filho com prazo total20s.

O conjunto de timers inclui backup, monitor, recover, RETENTION, monitor/retry
do scheduler. WhatsApp fica fora de qualquer retomada e deve estar previamente
desligado, junto com o worker. Nunca habilitar unidades nem alterar configuracao
para cumprir um teste. Trabalho ativo/pendente, drift ou resultado ambiguo bloqueia.
Nao drenar um job bloqueado na mesma backup.lock mantida pelo operador.

O armazenamento concreto exige paths fixos, metadados/revisoes CAS, permissoes
root e fsync; criacao inicial nao pode sobrescrever um arquivo surgido entre
check e criacao. Teste Linux/root usa somente diretorios temporarios descartaveis.
Teste de filesystem nao e prova de exclusao do Docker ou painel em producao.

PRE-REQUISITO AINDA EXTERNO: demonstrar exclusao continua de mutadores do painel,
Docker, arquivos e jobs manuais/configurados por toda a transacao. Callback,
objeto tipado, arquivo presente ou backup.lock sozinhos nao comprovam isso.
Os adaptadores nao devem receber callbacks que retornam True sem essa prova.
Armar/release continuam operacoes explicitas, com autorizacao separada para
release e identidade de evidencia final; nenhuma expiracao ou rollback automatico.

Nao instalar/armar esta versao na VPS antes do merge, revisao dos adaptadores e
plano operacional de exclusao. Nenhum CLI ou montagem automatica dos gates e
fornecido. KAN1409/19 Em andamento; aceites reais de corte/UI/dominio/retorno
continuam pendentes. Bot permanece OFF sem mensagens, QR ou logout.

## Pos-merge185: bloqueio de restauracao Redis, 02/12/2026

PR185 mergeado em 4f35c0c72a2c7d30dacfaa6a199f49d7bc3966fc. Biblioteca
instalada em diretorio separado, bundle
214fcf7a6adaa4097524e452bd9b9131b5ed75880edbc36dafb415afffbb4173.
Probe somente leitura confirmou os 15 arquivos e FullSpecs CLI/Engine iguais.
Servicos originais saudaveis, versoes 1537/1537/2447; bot e worker desligados.

O novo ensaio offsite isolado falhou antes do retorno de dados, no fingerprint
Redis. A repeticao instrumentada identificou redis-fingerprint-limit. Leitura
agregada confirmou um hash legitimo com 10.321 campos e 2.525.720 bytes:
ultrapassa o limite anterior de 10.000 campos, sem evidencia de corrupcao.
Download/decriptacao foram comprovados; cleanup interno e inventario posterior
sem recursos/lease restantes. O recibo oficial de restore nao foi alterado.
Essas tentativas NAO comprovam uma restauracao recente bem-sucedida.

A correcao eleva SOMENTE hashes a 25.000 campos, preservando ordenacao,
valores, expiracoes e algoritmo de digest. Mantem 16MiB cumulativos de bytes,
100.000 frames, 10.000 chaves/paginas e 10.000 elementos para os outros tipos.
MEMORY USAGE SAMPLES 0 continua antes das leituras completas; essa verificacao
nao equivale a um limite exato de heap Lua ou tempo de execucao.

Regressoes nativas sinteticas cobrem reload de 12.000 campos, corrupcao,
25.000 aceitos/25.001 rejeitados, limite global compartilhado, limites dos
demais tipos e digest identico ao anterior para dados antes aceitos.
Codigos de erro Redis conhecidos sao expostos sem payload; texto desconhecido
continua redigido e falha nunca se transforma em sucesso.

O prazo de trabalho usa o limite final menos 30s para preservar a reserva
de limpeza mesmo quando o relogio muda de precisao. Pin LF de restore.py:
fe63b71c2fbaa46bd9fca64ebafc5094c8dc9c739259f3f7fe0f22db262b8529.
NAO executar o novo rehearsal contra o canonico antigo nem contornar pins.
Apos merge/revisao, instalar esse arquivo com backup, lock e hash exato;
somente depois repetir o ensaio offsite e comprovar health/cleanup/recibo.
Esta entrega nao instala a correcao canonica nem autoriza corte da migracao.
KAN-140 permanece 9/19 Em andamento, bot OFF. Coletores/fencing ficam para
a proxima etapa, apos resolver e provar este bloqueio.

## Operacao continua apos merge184

PR184 mergeado em301a36e5b3dc887c9ef048dec2a9ad7d5e07dfea. Biblioteca
instalada em diretorio versionado separado, bundle
ada8892a0f21000e0e354a6a9adee688574eec6ee0b9bdd8ed33865ca88143fd,
sem alterar ponteiro ativo ou workloads. Revisor conferiu14blobs Git exatos.
Probe real somente leitura confirmou API1.56, statx e comparacao FullSpec
estrita CLI/Engine igual nos tres servicos, mesmas versoes1537/1537/2408.
Nenhuma mensagem, QR, logout ou ativacao do bot.

Preparacao real dos host-file mounts PASS em01/12: tres roles e oito arquivos
privados conferidos, fonte330e2732076c0f19eb525a49ea6f34fc47e042af09eb16c055c79ee798498357.
Controller existente desabilitado, jobs terminais, dominio nativo ausente
antes/depois e FullSpecs/versoes inalterados. Sem copia dos bancos, deploy,
rotas ou ownership. Recibo root postmerge184-stage.json indica explicitamente
live_gates_authorized=false: staged files nao liberam os gates de producao.

MigrationOperator compoe Coordinator e Routing em uma unica operation_scope.
A trava real do backup fica adquirida do begin da transacao de rota ate a
verificacao publica final; os metodos do mesmo coordenador reutilizam essa
trava sem abrir outro flock. Escopos aninhados, chamadas recursivas e uso de
outra thread sao rejeitados. A trava NAO comprova exclusao dos outros
mutadores do Docker/painel/proxy: o instalador deve cercar esses escritores.

O operador exige workload_check, verificadores de origem/destinos, gates e
quatro coletores de prova: antes do primeiro deploy, backend nativo direto,
HTTPS publico depois do corte e managed quiescente antes do retorno. Nao
tem CLI, credenciais, criacao de clientes nem valores padrao que liberem os
gates. Nao substituir esses coletores por callbacks que retornam True.

Na recuperacao explicita, before_rollback_resume restaura as rotas usando
a MESMA transacao duravel antes do primeiro resume de rollback. Retorno
nao comprovado, resultado truthy, excecao ou ambiguidade bloqueiam todos os
resumes. A retomada parcial reconfirma a rota, sem copiar os dados novamente.
Nao ha recuperacao automatica depois de uma excecao no corte. Estados legacy
ou copia incompleta permanecem rejeitados para reconciliacao manual.

Estes adaptadores e os testes offline/daemon descartavel nao constituem
aceite da migracao real. Ainda e necessario construir/validar os coletores
do host e o fencing externo, coordenar as provas de dominio/UI/persistencia e
concluir o corte e rollback operacional. KAN1409/19Em andamento; bot OFF.

## Instalacao pos-merge PR183: 01/12/2026

Merge36e631516b166555e3dda4791aa94558b0b9737d confirmado. A biblioteca
revisada foi instalada em um diretorio imutavel separado, sem trocar ponteiro
ativo, runtime canonico, servicos, rotas ou ownership. Os14arquivos foram
obtidos dos blobs Git exatos do merge, evitando conversao CRLF do checkout.
Bundle SHA256 ec6dc073fa1fe84c13a89a52276e30a15581357d8ef7918bd4ab43824a608aae,
em /opt/clicaepede/kan140-runtime- seguido desse hash. Diretorioprivado0700,
arquivos0600, importacoes sem bytecode verificadas, backup.lock e fsync.
Recibo privado install-183.json registra os hashes e o escopo library_only.

Conferencia posterior: mesmos IDs e versoes atuais dos servicos, todos healthy;
PostgreSQL1537,Redis1537,Evolution2408. O valor2199 registrado nas etapas
anteriores e historico, nao uma versao a restaurar. Registro oficial de restore
preservado, nenhuma lease/recurso temporario restante. Provideropen, webhook
e worker OFF, timerinactive/disabled. Pareamento preservado; nenhum envio/QR.

Instalacao nao equivale a execucao da migracao. A retomada parcial requer
ensaio nativo em daemon descartavel: nomes fixos de volumes/servicos nao podem
ser exercitados como fixture no host compartilhado da VPS. Continuam pendentes
cutover e aceites UI/dominio/ownership/rollback; checklist9/19,Em andamento.

### Integracao nativa descartavel

O ensaio revelou divergencia entre o inventario feito pelo CLI e a consulta
raw de ServiceSpec: Docker CLI service inspect usa insertDefaults=true.
Leitura somente consulta dos tres servicos reais confirmou que PostgreSQL e
Redis divergem sem essa opcao e sao iguais com ela, sem mudanca de versao.
O adaptador agora pede a mesma opcao fixa ao daemon. A comparacao completa e
CAS continuam estritos; nenhum campo/default e removido ou normalizado no
cliente para esconder drift. A biblioteca antiga ja instalada NAO foi
substituida por esta correcao ainda nao mergeada; nenhum cutover permitido.

partial_recovery_native.py executa o nucleo reconcile_partial com Engine
Unix real, ServiceSpecs completos/CAS, Files/backup.lock/publicacao/load reais
e verificadores reais de origem e continuidade. Usa nove volumes sinteticos
previamente ausentes, servicos de sleep em imagem BusyBox fixada e rede overlay
interna, sem dados de aplicacao, credenciais, portas ou WhatsApp.

Interrompe controladamente apos o rebind real do primeiro servico e depois
da substituicao/fsync da sentinela, antes de publicar o manifesto. Um novo
Coordinator deve concluir somente as etapas restantes, sem recopia, e uma
nova chamada nao pode alterar versoes/specs. Nao e prova de SIGKILL. O painel
e o preflight sao fixtures explicitamente locais: o teste NAO comprova os
gates de producao nem gestao pela interface real do EasyPanel.

Execucao somente no job dedicado Retomada parcial com Engine real, daemon
descartavel exclusivo, opt-in explicito e Linux root. Nao executar na VPS,
nao adaptar nomes/politicas para contornar bloqueios e nao usar resultado
desse teste como autorizacao automatica de cutover. Journal duravel registra
os recursos exatos antes de criar; limpeza restrita a esses recursos e pins.

## Reconciliacao parcial apos copia comprovada

A biblioteca managed_lifecycle.Coordinator oferece reconcile_partial() para
retomar explicitamente um rollback interrompido DEPOIS de persistir os tres
manifestos da copia completa. Nao ha CLI, retry automatico, nova copia,
redeploy ou alteracao de rota. Empacotar rollback_plan.py junto a biblioteca.

O reconciliador exige backup.lock, gates externos novamente comprovados,
fence duravel, controller desabilitado sem jobs pendentes e ausencia de
escritores nos volumes managed/originais. Uma copia historica e a ausencia de
escritores AGORA nao comprovam frescor: um escritor pode ter voltado e parado.
Por isso o callback rollback_freshness e obrigatorio. RollbackFreshness le os
volumes managed atuais no host Linux root, por descritores sem seguir links,
e compara seus manifestos com a copia duravel antes de rebinds e antes de
publicar ownership. Nenhum helper/container/copia e criado por essa leitura;
o prazo inclui o deadline do coordenador. Divergencia bloqueia, nunca recopia.

Tambem e obrigatorio RollbackTargets: captura os destinos imediatamente apos
a copia completa e antes de qualquer rebind. Confere os manifestos nessa
captura e persiste identidade de volume e nascimento/inode do diretorio de
dados. Na retomada verifica a identidade, sem exigir que os bytes continuem
iguais ao snapshot: escritas legitimas no rollback devem ser preservadas.
Remover/recriar um destino com o mesmo nome ou labels nao comprova continuidade.
Journal antigo sem esse pin continua manualmente bloqueado. Ambos os
verificadores precisam ser fornecidos ja no preflight do cutover.

Compara os ServiceSpecs completos
com a baseline: somente replicas e o rebind para volumes fixos de retorno
podem diferir. Drift, escritores estrangeiros e planos conflitantes bloqueiam
antes de alterar servicos. Atualizacoes restantes usam versao CAS; operacoes
ja observadas como aplicadas nao sao repetidas.

Depois de todos os rebinds, retoma somente os servicos ainda com zero replicas,
na ordem PostgreSQL/Redis/Evolution. Espera health dos tres antes de publicar
controle ativo. Uma publicacao interrompida entre sentinel e manifesto so pode
ser completada se o owner exato estiver registrado no intent duravel; nunca
reduz a geracao nem remove o fence. Owner ja publicado exige validacao canonica
e nao provoca novo restart/publicacao. Artefatos conflitantes nao sao sobrescritos.

Esta extensao tem testes de falhas offline e ainda exige ensaio operacional
nativo antes do corte real. Copia incompleta/sem manifesto, autoridade legacy
e conflitos nao comprovados continuam bloqueados para reconciliacao manual.
O resultado nativo de132.023s abaixo valida dados/retorno isolados, nao esta
nova retomada operacional. Bot OFF; sem modificacao da instalacao real.

## Resultado pos-merge PR182: 24/11/2026

PR182 mergeado em 5cf27c5dbd80658b45649556f4cbcca1195a2c91. O recuperador
v2 foi instalado no caminho canonico sob backup.lock, com copia privada da
versao anterior, substituicao atomica e modo root0700 preservado. SHA256:
aaed3e17a38941b1f4ec6a1b93fecf3062a4eff2290128753101c3ed67041a84.
Smoke test canonico retornou status ok / code no_lease. Nao reinstalar
presumindo que o recuperador antigo ainda esta no caminho canonico.

O ensaio integrado REAL passou em 132.023s, gate
isolated-compose-latest-return, tentativa f0dd43b3316f44e6b5b5e1a5b5ed14e6.
Backup offsite real de QA, hash e decriptacao verificados; 37 tabelas,
1247 linhas, uma instancia e uma sessao. Canarios novos de PostgreSQL,
Redis e arquivos da sessao sobreviveram a copia fisica para volumes novos
e a recriacao. HTTP sem chave/invalida401, valida200, leitura de sessoes
e conexoes reais PG/Redis aprovados apos o retorno. Clone sem WAN/proxy/portas.

Cleanup confirmado: lease e recursos temporarios ausentes, volumes originais
preservados e hash do registro oficial last_restore.json igual antes/depois.
Os tres servicos originais continuam healthy, com mesmos IDs e versoes
1537/1537/2199. WhatsApp open, webhook/worker OFF e timer inactive/disabled.
Nenhum envio, QR ou logout. Aplicativo permanece na Vercel.

Revisao independente aprovou os recibos, bundle contra o merge e estado
final desta etapa isolada. Relatorio portatil anexado ao
[comentario10968 da KAN140](https://gustavosworkspace-15436204.atlassian.net/browse/KAN-140?focusedCommentId=10968).
Este resultado substitui apenas as notas historicas de instalacao v2 e
ensaio integrado ainda pendentes; nao repetir o ensaio sem motivo.

**Ainda nao houve cutover.** Implementar/revisar reconciliacao operacional
de estados parciais antes da migracao real e completar ownership/fencing,
gestao UI, dominio e rollback operacional. O retorno isolado aprovado nao
equivale ao aceite desses itens. KAN140 permanece Em andamento, 9/19; bot OFF.

## Retorno com dados recentes: continuidade de 24/11/2026

PR181 mergeado em c660b33. A nova etapa acrescenta o registro duravel exato
dos recursos temporarios usados no ensaio de retorno, sem alterar o runtime
real nem habilitar o bot. Os estados historicos abaixo descrevem entregas
anteriores, nao o aceite final da migracao.

- Lease v1 continua restrita aos recursos originais. A extensao v2 registra
  antecipadamente ate tres volumes novos e doze helpers de copia, por nome
  exato. Labels sozinhos ou um prefixo de nome nao autorizam exclusao.
- O recuperador valida todo o inventario e os mounts antes de remover
  recursos. Um helper sem label ou com volume externo bloqueia a limpeza.
  Nada e removido com prune ou varredura generica de volumes.
- O modo KAN140_LATEST_DATA_RETURN=true do rehearsal_offsite.py exige o
  recuperador atualizado instalado no caminho canonico, byte a byte igual
  a fonte revisada. Sem ele, falha antes do download/restauracao e das
  escritas sinteticas. O restore Compose padrao permanece separado.
- O ensaio opcional restaura um backup de QA isolado, valida a aplicacao,
  grava canarios novos em PostgreSQL, Redis e arquivos de sessao, para os
  escritores, copia os dados atuais para volumes NOVOS e recria o conjunto.
  O aceite exige igualdade dos dados, conexoes reais da aplicacao e cleanup.
  Nenhum acesso connect/send/QR ou rota externa faz parte deste ensaio.
- Testes offline e uma fixture Docker de SIGKILL nao equivalem ao aceite
  nativo integrado com dados restaurados. Nao publicar esse aceite antes de
  instalar o recuperador revisado e executar o modo opcional com sucesso.

Continuam bloqueantes a recuperacao operacional parcial do corte real e
os aceites de gestao UI/dominio/rollback. KAN140 permanece Em andamento,
9/19; bot OFF. Esta entrega nao executa a migracao dos servicos reais.

## Engine nativo e roteamento: retomada apos PR180

PR180 mergeado em 499a1d2. A Evolution real ainda esta no Swarm original,
saudavel, com worker/timer e webhook pausados. Nenhum ownership foi ativado.
O aplicativo confirmou numero inactive, sessao paused e assistente paused.

### Provas novas executadas em 23/11/2026

- Docker Engine29.8.2/API1.56. Adaptador stdlib pelo socket Unix fixo,
  requests/responses limitados, deadline por chamada e global, sem retry.
  Atualizacoes enviam o ServiceSpec inteiro e versao CAS; somente replicas
  e rebind para volumes fixos de rollback sao permitidos.
- Fixture nativa unica, imagem PG fixada, rede interna, tmpfs no destino
  PG, sem dados reais ou portas: replicas0->1(healthy)->0, ServiceSpec
  preservado e snapshot obsoleto rejeitado localmente. Nao alegar que foi
  exercitado um conflito CAS no daemon. Attempt3a87530776ed4730878ee719fd553ebe,
  cleanup_verified=true; inventario posterior sem servico/rede/container
  com o label da tentativa. Registro running antes das mutacoes e reserva
  de cleanup independente; create ambiguo ausente nao vira limpeza PASS.
- Prisma somente leitura: todos os57 nomes/checksums do container corrente
  correspondem ao historico aplicado. A origem pristine ainda nao estava
  comprovada nessa primeira observacao; recibo sem image_origin_verified
  nao libera startup/corte. Nenhuma migracao pendente/incompleta
  nao revertida. Sem DDL ou reparo. SHA do historico
  8f07210a99d89311a0cddb4847e627795bca488d3e6aae65b831770e409022fb.
  Este resultado precisa ser revalidado dentro da janela real de corte.
- Observacao FINAL pristine aprovada e executada: fixture
  kan140-prisma-fixture-d49cb6c1c77d433b940fe104c0fea7a3; imagem/ID4303...
  fixados, sem app/healthcheck/rede/secrets, rootfs readonly e tmpfs impedindo
  volume anonimo. Manifesto53684b792cae57f2575607c0c059136e7a98315be0862e50c2600b662b3d314e
  vincula os57 arquivos originais ao observer read-only do PG, com timeout
  SQL5s/lock2s e snapshot repeatable-read. image_origin_verified=true e
  pristine_cleanup_verified=true. Nenhuma migracao pendente/incompleta.

### Coordenacao e roteamento preparados, nao aplicados

O retorno permanece fenced enquanto os tres servicos Swarm ainda nao
estao saudaveis. Somente depois publica ownership ativo. Intents de rebind
e a autoridade dos dados ficam duraveis antes de qualquer mutacao.
O callback de configuracao efetiva confere entrypoint/comando, env da imagem
mais overrides, healthcheck, recursos, logs, redes, aliases e portas.
Essas verificacoes de workloads finais ainda nao foram executadas nativamente.

O dominio nativo deve ser registrado DEPOIS de parar/copiar os escritores
antigos e materializar a fonte, mas ANTES do primeiro deploy: o EasyPanel
gera aliases do proxy a partir dos dominios nesse momento. Registro, corte
das duas rotas legadas e verificacao externa sao etapas separadas, com
intents e CAS. Antes do corte, o gate usa API DIRETA do novo backend401/200,
alias/config do proxy, saude e ownership. HTTPS publico atribuido ao nativo
so pode passar APOS retirar a rota concorrente; nao criar um gate circular.

O arquivo kan131-qa.yaml real tem SOMENTE quatro routers: dois blockers
priority3 e dois da Evolution priority100. A politica administrativa esta
no custom.yaml separado. Nao exigir guards inexistentes no primeiro arquivo,
nao sobrescrever custom.yaml e nao recriar prioridades para forcar o teste.
ListDomains sem filtros retornou uma lista vazia, por leitura autenticada.
Nenhum dominio novo foi criado nem rota removida nesta etapa.

### Bloqueios reais para o corte

Recuperacao parcial ainda exige reconciliador operacional: o lifecycle
recusa replay de rebind/copia/publicacao ambiguos. A autoridade legacy
permite APENAS copiar dados originais ATUAIS para rollback NOVO quando
nunca houve possivel escrita managed; jamais retomar um snapshot antigo.
Depois da fronteira managed-may-have-written, o retorno usa dados managed.

O ensaio integrado PG/Redis/sessao com escritas recentes e retorno precisa
de extensao da lease e do recuperador SIGKILL para seus recursos dinamicos.
O candidato nao foi publicado no repo nem executado: mocks ou uma simples
lista em memoria nao comprovam recuperacao. Nao aplicar o corte enquanto
esses gates estiverem abertos. KAN140 continua sem aceite final. Jira nesta
sessao exige reautenticacao; evidencias locais nao sao anexos publicados.

Revisao independente tambem fechou regressao de containment: o teste completo
de conformidade nao bloqueia parar um container comprovadamente nosso.
Redis com entrypoint explicito nao herda CMD da imagem; Labels nulos e
StartInterval zero/default sao tratados, sem aceitar seccomp/ExtraHosts/DNS
inesperados. Timeout de createDomain com inventario vazio permanece resultado
desconhecido, nunca rollback concluido; nao repetir POST para destravar.

## Atualizacao de 23/11/2026

PR179 mergeado em d36cdb1. Executor instalado nos caminhos canonicos com
hashes conferidos. Restore Compose pos-merge PASS61.017s, tentativa
d7c2505299824a388cf2cd491741900f: 37 tabelas/1243 linhas, uma instancia e
sessao, conexoes PG/Redis reais, reinicio, integridade e cleanup. Recibo
oficial anterior preservado. Nenhum corte de producao foi realizado.

### Controlador nativo: ensaio com arquivos ficticios

Projeto clica-qa ja existia vazio. Criado um unico controller evolution-qa
com servico sintetico: imagem PG fixada, sem servidor PostgreSQL iniciado,
sem rede, portas ou volumes reais. Dois arquivos ficticios iguais sob
diretorio root0700 foram montados somente para leitura. O comando efetivo
confere acesso e igualdade desses arquivos. Container inspecionado com
binds, imagem, entrada e comando exatos; exit0 e sem OOM.

A primeira tentativa falhou antes de criar containers. EasyPanel2.38.1
createComposeService armazena source inline, mas o deploy automatico nao
encontrou code/docker-compose.override.yml: o diretorio de codigo ainda
nao existia. Confirmado no codigo instalado, por leitura: o endpoint
suportado updateComposeSourceInline materializa docker-compose.yml.
Usar esse endpoint com a fonte exata e depois deploy resolveu o ensaio.
Nao criar arquivos internos do painel manualmente, nao montar a arvore
de segredos no manager nem reiniciar o EasyPanel para contornar isso.

Materializacao passou: projeto Docker Compose clica-qa_evolution-qa,
dois binds de host lidos e controller enabled=false apos stop e readback.
Jobs terminais conferidos. Nao repetir create. Intento persistido antes
da materializacao impede retentativa entre processos; container anterior
com o mesmo nonce rejeita a prova. Resultado ambiguo exige inspect/reconcile,
nao repeticao automatica de deploy. SIGTERM/SIGINT fazem unwind e cleanup;
SIGKILL/perda do processo exige reconciliacao manual pelos registros.

HTTP200 vazio em mutacoes void e um ACK valido do painel, nao uma prova de
estado. Reads vazios continuam rejeitados. Token de login chega somente
em memoria por SSH/stdin; logout revoga a sessao. Nenhuma credencial, fonte
privada ou log bruto e emitido em diagnosticos.

### Transferencia fisica: ensaio independente

volume_transfer.py oferece transferencia offline com destinos novos e
quiescencia de escritores, manifestos TAR limitados e hashes de conteudo,
UID/GID, modos e diretorios. Recusa links e tipos especiais. O rollback
copia os dados ATUAIS gerenciados para volumes de retorno novos; nunca
sobrescreve o volume legado com um snapshot antigo.

Ensaio nativo com tres volumes aleatorios passou sob backup.lock: copia
inicial (10bytes/3entradas), escrita nova somente no destino e retorno
(27bytes/4entradas), com bytes e metadados conferidos por oracle separado.
Fonte inicial preservada e cleanup_verified=true. Todos os helpers sem
rede/portas, rootfs readonly, imagem exata e capacidades restritas.
Sinais controlados percorrem cleanup; SIGKILL nao oferece essa garantia.
Esse ensaio nao inicia banco nem comprova consistencia transacional ou
rollback do controlador real: complementa, nao substitui, o restore acima.

### Estado e limites

managed_lifecycle.py e uma biblioteca sem CLI de ativacao. Sob backup.lock,
registra intents antes das mutacoes, publica fence antes da parada, exige
desired=0 e ausencia de escritores, usa destinos novos e emite ownership
somente depois da verificacao. Retorno explicito copia dados atuais para
volumes de rollback novos e publica geracao/ServiceSpec completos antes
de retomar os servicos. Nao remove o fence nem reproduz mutacoes ambiguas.
Falhas ou interrupcoes de rollback parcial exigem reconciliacao manual.
Dezesseis testes offline cobrem ordem, falhas antes/depois das mutacoes,
polling transitorio, colisao de identidade e preservacao dos dados atuais.
Regressoes usam o atomic writer e runtime.load reais para validar os pins
do rollback, reservam prazo independente para containment apos timeout e
recusam fonte estrangeira antes de desabilitar o controlador.
Isso nao comprova operacao real: a integracao do SDK Engine full-ServiceSpec
e os gates externos continuam explicitamente bloqueados por padrao.

Swarm original permanece unico runtime real, com tres servicos saudaveis
e volumes originais. Nenhum ownership/fence ativo, rota alterada, mensagem,
QR ou reconexao. Worker OFF e timer inactive/disabled. Controller do painel
contem APENAS fixture desabilitada, nao a Evolution real administravel.

Faltam corte com dados reais, dominio nativo sem rota concorrente,
rollback operacional e aceite do backup/monitoramento no runtime final.
Nao mover KAN140 para Teste/Done por esses ensaios. Conector Jira nesta
retomada pediu reautenticacao; evidencias locais nao equivalem a anexos
publicados no Jira.

## Atualizacao de 22/11/2026

PR178 mergeado em d406b9a. runtime.py, backup.py e monitor.py aprovados
instalados na VPS sob backup.lock, com hashes anteriores conferidos e
backup de codigo. Sem manifesto ativo, reinicio de servico ou cutover.
Bot permanece explicitamente pausado no aplicativo, webhook e worker.

Novo backup oficial e restore offsite apos instalacao: PASS em 52.406s
(validador49.139s), 37 tabelas/1243 linhas, 13 chaves Redis com AOF e uma
instancia/sessao. EVO_START inicia o servidor REAL: no digest instalado,
db:generate gera o cliente Prisma e start:prod executa node dist/main.
Nao executar deploy_database.sh/migracoes no ensaio de recuperacao.

### Ensaio integrado Compose

compose_restore.py reutiliza o validador oficial por uma classe separada:
recursos novos, volumes externos rotulados e um unico bridge internal com
gateway modes isolated. Sem rede do proxy, portas, DNS externo, bot/worker,
downloads/builds, endpoints de connect/send/QR/logout ou ownership de producao.
O servidor real, dependencias e dados restaurados sao usados; nao e um stub.
Healthchecks da imagem sao desabilitados somente no ensaio e substituidos
por readiness/API explicitos. Isso NAO comprova os healthchecks do cutover.

Compose cria um servico selecionado por vez, sem depends_on/links/build.
Na versao5.5.1 instalada, create nao oferece --no-deps; usar --no-build
--pull never. Valores literais sao escapados para impedir interpolacao de
$ em JS/shell/env. Secret copies ficam readonly sob pai root0700; JSON
gerado e env vazio sao600. O rollback/fencing canonico nao e alterado.

O ensaio compara todas as linhas/sequencias pelo oracle limitado antes do
startup e com Evolution parada apos o startup. Depois reinicia PG/Redis e
Evolution e repete integridade/API/dependencias. Conexoes reais sao atribuidas
ao IP do container Evolution em pg_stat_activity e CLIENT LIST, excluindo
probes/loopback/ping; nao basta o script conseguir conectar aos bancos.
Arquivos de sessao sao comparados quiescidos antes/depois do reinicio por
stream TAR sem extracao, com limite total72MiB, dados64MiB, 10000 entradas
incluindo diretorios e deadline. Links e tipos especiais sao rejeitados.

rehearsal_offsite.py e opt-in Linux/root. Confere hashes dos modulos canonicos,
carrega caminhos exatos e rejeita caches de modulo. Usa o downloader/offsite
canonico sem editar seus arquivos, chaves ou recibo oficial. Identidade age
somente por stdin. O resultado separado last_compose_rehearsal.json usa UUID
de tentativa e running/finalizing antes de PASS; erros nao reaproveitam PASS
antigo. PASS exige limpeza booleana verdadeira, plaintext removido, recibo
persistido e lease liberado. Saida publica so contem contagens, flags e digest.
Consumidores devem usar o attempt do resultado da execucao, nao apenas um
recibo historico. Falha anterior ao inicio validado nao atualiza o recibo.

### Evidencias desta etapa

- Probe nativo SIGKILL sintetico: PASS2.707s, recuperador canonico removeu
  tres recursos e dois diretorios, lease ausente e IDs ativos inalterados.
  O container fixture nunca iniciou e nao tinha credenciais/dados reais.
- Ensaio Compose com backup REAL de QA: PASS66.754s, 37 tabelas/1243 linhas,
  uma instancia/sessao; PG semantic rows/sequences, Redis AOF, API401/200,
  dependencias reais e reinicio dos tres componentes validados. Arquivos
  de sessao e cleanup confirmados. Sem mensagens nem reconexao fisica provada.
- Tentativa4b951b5ef51a47969a9b0f2b26d03b7c; fingerprint do PG
  4a59ced2be36573caa78fd194e962b40872cbe0443586545632740519ffd4ce3.
- 377 testes locais:352 PASS/25 SKIP. Skips nao contam como aceite executado.
- Falhas de fixture/pacote e flags CLI foram preservadas, nao convertidas
  em sucesso. A tentativa real A falhou antes de iniciar os servicos por
  representar CapDrop como CAP_NET_RAW; o teste agora aceita somente essa
  grafia ou NET_RAW e continua rejeitando ausencia/CapAdd. Cleanup confirmado.

O ensaio prova restauracao integrada em Compose, NAO administracao dos tres
servicos pelo EasyPanel, transferencia de rota, corte/rollback de dados em
producao ou notificacao WhatsApp. Esses itens seguem pendentes. KAN140 fica
Em andamento e9/19; nao mover para Teste/Done por este resultado isolado.

## Atualizacao de 21/11/2026

### Pos-merge PR177 e novo gate de retorno

PR177 mergeado em 36887b8. Os adaptadores aprovados foram instalados com
backup de codigo, verificacao dos hashes anteriores e backup.lock exclusivo.
Nenhuma propriedade ativa foi publicada e nenhum cutover foi executado.
O backup oficial posterior (15:49:51 UTC) e o restore offsite passaram:
46.021s, PostgreSQL 37 tabelas/1242 linhas, Redis AOF, instancia/sessao
armazenada e limpeza isolada. O restore continua sendo o validador oficial
existente; nao comprova o startup completo das tres aplicacoes em Compose.

O retorno passa a ter ownership explicito runtime=swarm, state=active e
geracao nova. Nao remover managed/ownership para voltar ao legado. Publicar
swarm.json com IDs completos e ServiceSpecs exatos, ContainerSpec SHA-256,
volumes kan140_rollback_* e recibo compose-disabled.json vinculado a geracao
e hash da fonte. O recibo so pode ser emitido APOS desabilitar o controlador
Compose via API suportada e provar ausencia de escritor concorrente. Ele
nao substitui essa acao. Os markers usam service_id no Swarm e container_id
no Compose; nunca aceitar marker de geracao/backend anterior. Fonte e
ServiceSpec permanecem exatos; somente omissoes dos defaults Docker conhecidos
sao equivalentes no TaskSpec (runtime, DNS vazio, grace 10s e restart padrao).

swarm_control_test.py e opt-in: cria tres sleepers sinteticos com imagem PG,
volumes separados, namespace privado e limites pequenos. Valida pausa/retorno
com novo container, marker obsoleto recusado e controlador oposto bloqueado.
Nao testa Evolution/Redis como aplicacoes, dados reais ou um corte completo.
As tentativas com falhas de fixture/defaults/cleanup foram preservadas.

data_snapshot.py e um oracle read-only de ensaio, ainda NAO integrado ao
arquivo de backup nem ao restore oficial. Compara hashes das linhas completas,
duplicatas, SQL NULL versus JSON null e estado exato de sequencias. Identificadores
sao cotados no servidor e search_path restrito a pg_catalog. Exige quiescencia
externa para comparar sequencias, que nao sao transacionais. Limites:
512 tabelas/sequencias, 100000 linhas/tabela, resposta 512KiB, linha estimada
1MiB, statement 8s/transaction 60s. Tipos nao suportados nao nulos, JSONB
comprimido/grande ou numeros extremos falham fechado; nao emitir comparacao
parcial como aceite. PG nativo isolado passou em 24.168s, incluindo coluna
chamada t, overload em public, TOAST e numericos JSONB adversariais.

Firewall Hostinger 369765 sincronizado e associado a VPS2017403: SSH somente
origem /32 autorizada, HTTP/HTTPS liberados, sem regra para 3000. IPv6 externo
chegou ao 443 e recebeu 418; 3000 expirou. Loopback/global IPv6 tambem negados
no proxy. Isso e evidencia de acesso, nao prova que a migracao aconteceu.

Ainda faltam ensaio conjunto com dados reais isolados, gestao UI, dominio
nativo Evolution, transferencia unica de ownership e rollback de dados.
Bot e worker permanecem desligados. Nao mover KAN-140 para Teste/Done por
terem passado os probes sinteticos.

KAN-161 encerrada apos PR176 mergeado e restore **canonico** offsite PASS
em 43.294s. Hash, descriptografia, PostgreSQL (37 tabelas/1241 linhas),
Redis apos reinicio AOF, instancia/sessao armazenada e cleanup aprovados.
Isso libera a preparacao da migracao, nao significa que ela aconteceu.

O administrador autorizou explicitamente recriacao controlada em Compose,
com breve indisponibilidade da Evolution QA, preservando identidade, dados,
versoes e bot desligado. Tambem aprovou a diferenca de secrets: arquivos
root-only montados somente para leitura substituem secrets do Swarm.
Essa alternativa nao tem a mesma protecao em repouso do secret Swarm.

Estado atual:

- DNS painel.clicaepede.com.br aponta para a VPS Hostinger; nameservers
  continuam no provedor autoritativo existente, sem alteracao de MX/app.
- HTTPS nativo EasyPanel ativo, HTTP redireciona 301 e serveOnIp=false.
- Politica deny-only no proxy restringe origem IPv4 administrativa /32,
  bloqueia hostname alternativo e preserva o login proprio do EasyPanel.
- Chrome real isolado: pagina HTTPS, login e logout passaram. Origem
  diferente e X-Forwarded-For falsificado receberam 418. API listProjects
  sem autenticacao recebeu 401; getUser pode retornar null/200 e nao e
  oracle de autorizacao. Evolution segue HTTPS 200. Porta publica 3000
  nao respondeu dentro do timeout, nao usar isso como teste de todas as portas.
- Projeto vazio clica-qa criado e confirmado por API suportada. Ainda nao
  existem Evolution/PostgreSQL/Redis gerenciados por esse projeto.
- Plano Compose validado pelo Docker Compose 5.5.1 instalado, somente
  config --quiet --no-interpolate, sem iniciar recursos. Nao e ensaio
  funcional de Compose nem prova de migracao/persistencia/rollback.
- Stack Swarm original continua saudavel e permanece unica escritora.
  Worker desabilitado, timer inactive/disabled, sem novo QR/envio.

## Operacao do painel

URL diaria: https://painel.clicaepede.com.br. Cada operador deve usar conta
nominal e origem aprovada. As credenciais locais e recibos administrativos
permanecem fora do Git/Jira em diretorio privado. MFA nao foi comprovado;
nao declarar configurado. O controle de acesso aqui e origem restrita mais
login proprio, nao apenas URL oculta.

Se o IP administrativo mudar, acessar pelo tunel SSH nominal de recuperacao
e atualizar a politica via setCustomConfig. Nao abrir 3000. Adicionar o novo
IP antes de remover o anterior apenas durante janela autorizada; verificar
o acesso e revogar a origem/conta que nao deve mais operar. O teste de
origem usa ClientIP, nunca cabeçalhos X-Forwarded-For enviados pelo cliente.
IPv6 nao integra a allowlist; antes de adicionar um operador IPv6, revisar
a politica e comprovar negação/aceite reais, sem liberar redes amplas.

O tunel e encaminhamento local para o servidor remoto, nao hospedagem no
computador do operador. Continuar usando a chave nominal e known_hosts
previamente aprovados; nao resetar senha novamente para automacao.

TLS e dominio pertencem ao mecanismo nativo setPanelDomain do EasyPanel.
Preservar o resolver ACME e monitorar validade/erros de renovacao. Os guards
nao criam backend nem emitem certificados; apenas negam acessos.
Rollback de acesso: pelo tunel, restaurar via APIs suportadas os valores
anteriores de setPanelDomain/setCustomConfig guardados nos recibos privados,
mantendo guards existentes e porta publica 3000 fechada. Nao copiar um
snapshot antigo de /etc/easypanel sobre o banco atual do painel.

## Plano Compose sem efeito colateral

scripts/infra/kan140/compose_plan.py recebe bytes JSON do stack canonico,
SHA-256 previamente aprovado e uma geracao inteira positiva. Nao faz I/O,
nao le segredos, nao cria containers e retorna deployment_permitted=false.
O hash deve vir do baseline revisado, nao ser recalculado cegamente depois
de uma alteracao nao aprovada. O ensaio atual conferiu o baseline canonico
03f48f5cd3d1a11ea766754bb369d72ceff4e6524bff46263298a6bd652d28d1.

A traducao preserva digests, entrypoints/redator, healthchecks, env nao
secreto, logging 10m/3, limites CPU/RAM e reserva de memoria. Remove politicas
exclusivas de Swarm (placement/update) e usa restart unless-stopped. O delay
de restart e a reserva de CPU do scheduler Swarm nao sao garantidos por
essa traducao Compose. A rede bridge interna isola bancos; somente Evolution
integra a rede proxy existente e attachable. Nenhuma porta e publicada.

Os tres volumes externos kan140_qa_* devem existir e conter dados validados
antes de criar o servico; external=true impede criacao silenciosa pelo
Compose. Nao compartilhar os volumes ativos clica-evolution-qa_*.
Configs sao copias root-owned em /etc/clicaepede/kan140/configs; secrets
referenciam copias dedicadas em /etc/clicaepede/kan140/mount-secrets.
Ambos os diretorios devem ser root:root 0700, com arquivos 0444 montados
readonly para permitir leitura pelos UIDs dos containers. A travessia dos
diretorios continua proibida aos outros usuarios do host. Os originais de
recuperacao em /etc/clicaepede/evolution-qa/secrets continuam 0600, inalterados.
O manifesto privado exige hashes revisados das oito copias. A sintaxe Compose
nao prova permissoes efetivas: testar init fresco, volume restaurado, UID
PostgreSQL, healthchecks e negacao de travessia no host antes de ativar.
O plano nao comprova que arquivos, permissoes, volumes e dados existem;
esses sao gates independentes do corte.

Ensaio nativo sintetico compose_mount_test.py: PASS em 11.177s na VPS,
com PostgreSQL 17.11 fixado, network none, sem portas e limite 256MB/0.25CPU.
Comprovou init fresco/role restrita, leitura pelo UID postgres, binds readonly,
negacao de travessia pelo UID 65534 no host, reinicio com persistencia e
cleanup exato de container/volume. Nao usou credenciais, banco ou sessao reais.
A primeira tentativa falhou na fixture (senha sintetica sem newline para
read -r) e no diagnostico de ausencia do Docker; foi preservada, corrigida
e repetida em novo diretorio. Nao representa restore de dados reais para
Compose, migracao completa ou teste de toda a aplicacao.

## Contrato preparatorio de ownership

Os adaptadores Compose do PR177 ja foram instalados conforme a atualizacao
acima. A extensao de retorno Swarm desta etapa ainda e candidata em revisao.
Os testes offline nao substituem aceite nativo do backup/monitor com Compose.
Nao escrever um manifesto ativo apenas para ultrapassar os gates.

O controle privado usa /etc/clicaepede/kan140/managed (sentinela duravel) e
ownership.json, ambos root-owned 0600. O manifesto schema=1 associa runtime
compose, state active, generation inteira, projeto Compose real, imagens por
role, volumes explicitos, source.path/source.sha256 de compose.json e
mount_hashes das quatro configs e quatro copias de secrets. O nome do projeto
Docker deve ser observado na implantacao gerenciada; nao assumir que coincide
com o nome do projeto exibido na UI.

Sem ambos os arquivos, somente o legado anterior a migracao e permitido.
Se existe qualquer um, ausencia do outro, estado de transicao/bloqueio,
hash/permissao incorreta ou geracao divergente rejeitam a operacao sem fallback
para Swarm. Uma falha apos publicar a sentinela deixa a barreira instalada;
nao remove-la automaticamente para fazer scripts antigos voltarem a funcionar.

O backup usa o lock estavel /var/lib/clicaepede/kan133/backup.lock e vincula
o marker de manutencao a geracao/projeto/hash da fonte e ID exato do container.
O adaptador somente para/inicia container existente validado; nao executa
compose up para recuperar um container ausente. O arquivo canonico KAN132
continua no backup para manter compativel o verificador isolado existente,
junto com o novo manifesto, fonte, configs e copias de montagem criptografados.

A barreira e cooperativa entre scripts revisados, nao impede um root de
executar docker diretamente. A janela de corte precisa impedir redeploys na
UI e reconciliar operacoes em curso; as travas e os markers devem ser testados
com falhas e reinicio antes de se declarar ownership transferido.

## Gates pendentes antes do corte

O PR desta etapa prepara acesso/plano/fencing. Nao marcar a tarefa inteira
como Teste/Done antes do corte e dos aceites abaixo.

1. Instalar somente codigo revisado/mergeado, com backup de recuperacao.
2. Adaptar e validar backup, monitor e recovery ao manifesto de recursos,
   geracao e ownership. Nunca inferir backend pela ausencia de container.
3. Cercar todos os mutadores legados: KAN132 deploy/publish/verify restart
   e cleanup, KAN133 backup/recover/install e KAN151 maintain apply.
   Reconciliar markers pendentes e controlar retries/boot; parar so o
   backup.timer nao impede recovery ou um deploy manual antigo.
4. Ensaiar restauracao e rollback com dados em ambiente isolado sem egress,
   incluindo contrato de novos recursos no backup criptografado.
5. Executar parada controlada com lock unico e writers legados ausentes;
   criar servico Compose por API suportada, sem edicao LMDB/labels falsas.
6. Validar API autenticada, dados, dependencia PG/Redis, pareamento e
   persistencia; confirmar UI gerenciavel e dominio Evolution nativo sem
   rota legada concorrente. Teste de transporte requer autorizacao separada.
7. Desativar antigos somente apos aceite, preservando volumes/secrets e
   rollback. Nenhum prune automatico, reativacao do bot ou migracao do app.

As secoes historicas abaixo registram o baseline anterior; os bloqueios
DNS/login/KAN161 foram resolvidos conforme os recibos desta atualizacao.

## Estado em 19/11/2026

Retomada apos suspensao da VPS. Nao houve cutover, nova stack, alteracao de
proxy, reinicio, escala, reset de administrador ou envio de mensagens.
O app continua na Vercel e o banco comercial continua no Supabase.

Inventario via SSH: Evolution, PostgreSQL e Redis saudaveis, uma tarefa por
servico, tres imagens fixadas por digest e um escritor observado por volume.
Docker secrets e configs preservados; workloads sem portas publicadas.
EasyPanel 2.38.0 com setup concluido (nao comprova login). Sessao Evolution
open; flags de worker WhatsApp e billing desabilitadas. Backup capturado em
19/11/2026 12:00:39 UTC e verificado 12:01:16 UTC, sem recuperacao pendente.
Isso nao substitui novo ensaio de restore para a migracao.

DNS painel.clicaepede.com.br ausente. Nameservers observados:
nspro86.hostgator.com.br e nspro87.hostgator.com.br.

## Bloqueios externos

1. Administrador do DNS deve criar somente A painel, apontando ao IPv4 atual
   da VPS QA. Confirmar na zona autoritativa; nao trocar nameservers, MX,
   verificacoes, dominio do app ou Evolution.
2. Disponibilizar acesso administrativo nominal ao EasyPanel pelo tunel.
   Nao redefinir senha, ler hashes ou criar segundo administrador para
   contornar a autenticacao. Credenciais por canal seguro, nunca Jira/Git.
3. Aprovar janela de manutencao depois do ensaio de restore/rollback.
   Reconexao fisica e mensagens exigem teste combinado; nao religar o bot.

## Preflight reproduzivel

Executar por SSH: sudo python3 preflight.py --expected-ip IP_DA_VPS_QA.
Pode enviar o script pelo stdin: sudo python3 - --expected-ip IP_DA_VPS_QA.
Saida JSON; exit 2 para bloqueio/inventario indisponivel. Exit 0 significa
baseline saudavel, nao autoriza nem executa migracao.

Consulta apenas Docker, API local de status de setup e campos permitidos
do backup/configuracao. Nao emite senhas, env, logs, payloads, QR, telefone
ou conteudo de volumes. Nao comprova firewall externo, IPv6, acesso admin,
restore, reconexao ou exclusividade futura. Observacao pontual nao substitui
lock, fencing e revalidacao durante o cutover.

Testes offline:

    python -B -m unittest discover -s scripts/infra/kan140 -p '*_test.py' -v

## Caminho de migracao e gates

APIs oficiais documentam criacao/deploy de projetos e servicos. Nao foi
confirmada uma API suportada de adocao in-place da stack Swarm nesta versao.
Nao escrever no LMDB nem adicionar labels para simular projeto administravel.
Confirmar suporte a secrets, configs, redes internas e healthchecks antes
de escolher adocao ou recriacao controlada.

1. Obter login autorizado pelo tunel e inventariar configuracao efetiva,
   limites, healthchecks, redes/aliases, TLS, guards e redacao de logs.
2. Ensaiar backup/restore isolado com digests exatos, secrets, PostgreSQL/role
   restrita, Redis persistente e volume da sessao. Clone Evolution sem egress
   e sem concorrer com o numero pareado.
3. Criar contrato unico de recursos/ownership. KAN-132 deploy.sh e
   publish-route.py apontam para a stack antiga; KAN-133 backup.py,
   monitor.py e recovery tambem. Parar so backup.timer nao basta: recovery
   pode escalar a Evolution anterior no boot. Nao executar deploy paralelo.
4. Implementar/testar lock/owner/generation, IDs de servicos e volumes e
   reconciliacao de markers. Confirmar writer antigo ausente antes de iniciar
   substituto. Stop-first sozinho nao coordena duas stacks.
5. Configurar projeto QA e protecao admin antes do dominio. Proposta:
   restricao de origem no proxy mais login proprio com MFA, se suportado.
   Confirmar revogacao e acesso de recuperacao; basic auth nao e MFA.
6. Com DNS valido, usar mecanismo suportado para dominio/TLS. Preservar
   bloqueios de IP/IPv6/hosts alternativos e portas internas; testar
   reconciliacao e rollback sem roteadores concorrentes.
7. Cutover somente em janela aprovada, com unico controlador/escritor.
   Validar API autenticada, UI, dados/reconexao, timers, backup e monitor.
   Ensaiar rollback com dados: reverter imagem/DNS nao reverte escritas.
8. Desativar antigos apos aceite, preservando volumes/secrets/recuperacao.
   Nenhum prune automatico.

Nenhum criterio de migracao passa apenas pelo inventario. Manter KAN-140
em andamento ate implementar e comprovar checklist, depois enviar a Teste.

## Fontes

- [API EasyPanel](https://easypanel.io/docs/api)
- [App service](https://easypanel.io/docs/services/app)
- [Setup](https://easypanel.io/docs/api/setup/getSetupStatus)
- [Dominio](https://easypanel.io/docs/api/settings/setPanelDomain)
- [KAN-132](kan132-evolution-infra-runbook.md)
- [KAN-133](kan133-backup-observability-plan.md)
