# ZUPI — preparação de hospedagem (não homologada)

O projeto permanece em preparação. **Não está liberado para pedidos reais nem para exposição pública** até a homologação do banco, da segurança e da operação. Não há publicação nem link externo confirmados.

## Proteções adicionadas

A aplicação permanece local por padrão. O modo hospedado requer explicitamente `ZUPI_HOSTED=1`, `ZUPI_PUBLIC_ORIGIN` com uma origem HTTPS exata, `PORT` e uma conexão PostgreSQL fornecida com segurança na variável `DATABASE_URL`. O modo de demonstração não pode ser hospedado dessa forma.

Nesse modo, o cadastro inicial por HTTP é bloqueado, requisições verificam Host, origem e o protocolo encaminhado, e os cookies recebem o atributo Secure. O administrador inicial pode ser criado com `python server.py --init-admin` em um terminal privado interativo, com os mesmos parâmetros de ambiente e sem iniciar o servidor. Não inclua a senha em comandos, arquivos ou mensagens; o terminal pede nome e senha. O método precisa ser validado no provedor escolhido, inclusive quanto à disponibilidade de terminal privado.

A checagem de HTTPS pressupõe que o proxy elimine cabeçalhos fornecidos pelo cliente e que o backend não possa ser acessado diretamente. Ela não valida essa configuração de infraestrutura. Sessões com hash, expiração e revogação e limites de tentativas compartilhados passaram a ser persistidos no banco; testes locais usaram SQLite, inclusive com processos independentes. A implementação ainda não foi homologada no PostgreSQL. O limite global pode ser explorado para negar acesso e o controle usa janela fixa, com riscos de rajadas nas bordas e espera sob carga; são necessárias proteções adicionais e revisão antes da produção.

## Pendências obrigatórias

- Testar aplicação e concorrência de ponta a ponta em PostgreSQL isolado, incluindo falhas e reconciliação após resultados incertos.
- Criar banco de produção separado do banco de testes e configurar credenciais com menor privilégio e armazenamento seguro, sem enviá-las por chat.
- Validar proxy confiável, controles contra abuso, sessões duráveis, recuperação de acesso e testes de segurança antes da exposição.
- Definir e testar backup e restauração. O armazenamento temporário de planos gratuitos não é backup, e o plano gratuito do Render não é recomendado para produção.
- Homologar recebimentos, financeiro, caixa, cancelamentos, integração com plataformas, impressão e entrega. O caixa permanece bloqueado em PostgreSQL e não há conciliação automática.
- Tratar o fluxo fiscal aplicável com contador e fornecedor homologado. O sistema não emite documentos fiscais; fora da demonstração, a saída para motoboy está bloqueada.

O código versionado e os testes não incluem os dados, bancos ou credenciais. Uma cópia do código não é um backup operacional.
