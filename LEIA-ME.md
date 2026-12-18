# ZUPI DELIVERY PRO — fase 1

Aplicação web para avaliação local, com interface baseada na logo fornecida. **Ainda não está publicada na internet nem pronta para operação online com dados de clientes.**

## Iniciar demonstração

1. Instale o Python 3.12 ou superior, se necessário.
2. Abra um terminal nesta pasta e execute:

   ```
   python server.py --demo
   ```

3. Acesse http://127.0.0.1:8765/ no navegador e mantenha o terminal aberto. No primeiro acesso crie um usuário administrador e sua senha diretamente no sistema; não envie a senha pelo chat. Não existe recuperação de senha nesta versão local.
4. No painel, use **Criar pedido de demonstração** ou cadastre um pedido. Para experimentar o atendimento automatizado fictício, abra **Integrações → Simular cardápio guiado**. Em **Cardápio por link**, configure o cardápio e abra o link local. Os preços e dados nesse modo são fictícios; a simulação não envia mensagens ao WhatsApp.
5. Para encerrar o servidor, pressione Ctrl+C no terminal.

A demonstração usa `dados/zupi-demo.sqlite3`, isolado do arquivo `dados/zupi.sqlite3` usado sem `--demo`. As contas e dados de cada banco são independentes. Há autenticação e perfis para avaliação local, mas faltam controles e testes para produção. **Use somente dados fictícios, não exponha o servidor à internet e não utilize dados reais de clientes.**

## O que está implementado

- Pedido com múltiplos itens, tamanhos, complementos gratuitos, limite por tamanho, adicionais, descontos, taxa e total calculado no servidor.
- Configuração de preços e limites; o pedido mantém os preços do momento do cadastro.
- Número automático, persistência, proteção contra repetição da mesma solicitação e histórico das mudanças de status.
- Kanban com botões e arrastar para a próxima etapa, visualização da produção, alertas de atraso, histórico e cancelamento. Mudanças feitas em outra tela geram conflito para evitar sobrescrita de status.
- Painel com filtro de período, contagem de pedidos, valores de pedidos não cancelados, ticket médio e gráficos simples de pedidos por horário e dia e unidades por tamanho. Valores registrados não são necessariamente pagos nem representam lucro.
- Comanda e etiqueta pelo diálogo de impressão do navegador. Escolha a impressora térmica, papel de 80 mm e margens adequadas. A etiqueta gera uma página por unidade.
- A interface atualiza os dados a cada 15 segundos enquanto não se está editando formulários. A configuração e os pedidos são compartilhados entre abas que consultem o mesmo servidor e banco local.
- Cardápio local com editor de produtos, preços, complementos e adicionais. Há três espaços de promoções. Cada montagem fixa usa um produto ativo e ingredientes selecionados, já incluídos no preço; o cliente não pode alterar a montagem do item. A data é um dia específico no horário de Brasília. Desmarque **Ativa** e salve para pausar; use **Excluir promoção**, confirme e salve para liberar o espaço. Pedidos anteriores preservam seus itens e valores. Promoções antigas flexíveis exigem revisão antes de salvar a nova montagem. O editor afeta apenas o cardápio por link: pedidos manuais continuam com preços de Configurações. Use **Voltar ao painel** no topo; o link local não é compartilhável pela internet.
- Financeiro local com lançamentos manuais, categorias, pendências, quitação e resumo diário de movimentos. Pedidos não são automaticamente considerados pagos; lançamentos não demonstram lucro nem conciliação bancária.
- Caixa local restrito a administradores: um turno aberto por vez, fundo inicial, recebimentos confirmados manualmente, reforços, sangrias, pagamentos, estornos justificados, fechamento com contagem e divergência e consulta detalhada dos últimos 50 turnos fechados. As solicitações pendentes são associadas ao usuário que as iniciou e permanecem após falha de autenticação; use o mesmo usuário para reenviar. O saldo esperado fica visível antes da contagem: **não é fechamento cego**. PIX e cartões são somas informadas manualmente, não conciliação. O caixa é separado do financeiro antigo: seus dados não são sincronizados entre si; não some os totais nem duplique o registro.
- Auditoria local para acessos e ações implementadas desde a atualização, incluindo login, alterações de usuários, pedido/status, configurações, financeiro e caixa. Não registra senha ou token. A consulta mostra os últimos 500 eventos; não é inviolável nem recupera eventos anteriores.
- Fiscal: a demonstração registra pendências não emitidas; fora da demonstração a saída para motoboy está bloqueada por falta de fluxo fiscal seguro. Nenhuma nota é emitida ou autorizada. Consulte `FISCAL-MG.md`.
- Usuários locais com perfis Administrador, Atendente, Produção e Entregador; permissões verificadas no servidor. O administrador pode criar usuários, mudar perfil e ativar/desativar contas. Senhas e tokens de sessão são armazenados como hash; sessões têm validade de oito horas e podem persistir após reinício. Sessões anteriores à atualização em memória deixam de valer. A implementação ainda precisa de homologação no PostgreSQL.
- Área de integrações com estados explícitos e formulário para salvar referências não secretas: ID da loja iFood (UUID), ID numérico da loja aiqfome e telefone WhatsApp da loja. Salvar os dados não conecta os serviços. Não insira senhas, códigos, tokens ou chaves. Em detalhes do pedido, o botão WhatsApp abre uma conversa manual para telefone brasileiro com DDD; não envia mensagem por conta própria.

## Antes de publicar online

Render gratuito e Neon foram escolhidos para testes. O banco Neon isolado teve o esquema e algumas restrições verificadas, mas **a aplicação completa ainda não foi testada ou homologada com PostgreSQL**. O código contém uma adaptação inicial opcional por `DATABASE_URL`, com dependência declarada em `requirements.txt`. O servidor está propositalmente restrito a `127.0.0.1` e não deve ser simplesmente exposto à rede. A opção gratuita do Render é para prévia e testes, não operação real.

Antes de uma publicação real é necessário revisar e fortalecer autenticação e autorização, configurar HTTPS e cookies seguros, proteção contra abuso e tentativas de login, recuperação de acesso, sessões compartilhadas e segredos, proxy e origem, banco centralizado, concorrência entre instâncias, backups e restauração, segurança e privacidade dos dados e um plano de implantação apropriado à hospedagem escolhida. Também são necessários testes com várias pessoas, aplicativos parceiros e impressora real.

## Limitações desta etapa

- Estoque, receitas e custo, clientes, metas, exportações, backups, atribuição de motoboys e fechamento oficial de caixa ainda não foram implementados. Financeiro é básico e manual: não calcula lucro nem concilia pagamentos. Cancelamentos mantêm histórico e deixam de integrar vendas registradas no painel, mas não fazem estorno de pagamento ou estoque.
- WhatsApp automático, iFood e aiqfome ainda não estão conectados. O cardápio guiado está disponível apenas como simulador dentro do modo demonstração; gera pedidos fictícios no banco de demonstração, sem WhatsApp real. Existe um adaptador isolado para formatos de WhatsApp, mas ele não está ligado ao servidor nem faz chamadas de rede. Não há importação automática, sincronização de status nem envio automático de mensagens. Veja `INTEGRACOES.md`.
- Não há impressão silenciosa automática; o navegador pede confirmação. A impressão física e configuração de etiqueta precisam ser verificadas na sua impressora.
- Não há comprovante ou integração de pagamento, fechamento oficial de caixa ou cálculo de lucro. O caixa é uma primeira versão para avaliação, sem conciliação ou integração com os lançamentos financeiros antigos. A quitação manual não confirma um pagamento real. O produto não deve ser usado como sistema de produção ainda.
- O estorno registra ajuste e motivo, mas não transfere ou devolve dinheiro automaticamente. Um recebimento vinculado a pedido não pode ser relançado após estorno nesta versão; pagamentos parciais e divisão entre formas não são suportados. Cancelamentos não estornam pagamentos.
- Finalização e embalagem estão representadas pelo status único **Prontos**; a produção possui os botões de início e de pedido pronto.
- Formulários ainda não enviados podem ser perdidos ao atualizar. Pedidos do cardápio, pedidos manuais, lançamentos e caixa guardam solicitações pendentes neste navegador, com identificadores individuais, até uma resposta de sucesso válida. Em caso de falha, reenvie a mesma pendência; antes de descartá-la, confira o histórico, pois ela pode já ter sido registrada. Descartar a tentativa local não cancela o registro. Novas pendências manuais, financeiras e de caixa devem ser reenviadas pelo usuário iniciador; pendências antigas sem identificação exigem administrador. A fila não é um backup, pode expor dados em dispositivo compartilhado e não sincroniza entre dispositivos. Duas abas podem iniciar operações simultaneamente porque a verificação não é atômica; abas de versões antigas também podem disputar a chave legada. Feche prévias antigas e não use dados reais antes de resolver esses pontos.
- A autenticação local não tem recuperação de senha ou autenticação multifator. O entregador vê as entregas em aberto, sem atribuição individual. O controle de permissões e o cardápio precisam de auditoria de segurança antes do uso online.

A lista de riscos e pendências está em `REVISAO-SEGURANCA.md`. As correções locais não são uma auditoria completa nem autorização para publicar.

## Testes

Execute `python -m unittest -v test_server test_guided test_whatsapp_adapter test_pg_adapter` nesta pasta para rodar os testes automatizados da API local, do núcleo de cardápio guiado, caixa e adaptadores. Os testes do adaptador PostgreSQL usam conexões simuladas e são ignorados se `psycopg` não estiver instalado; para executá-los, instale as dependências de `requirements.txt` em um ambiente virtual isolado. Eles cobrem validação, valores, repetição de solicitação e de evento, fluxo fictício, bloqueio do simulador fora da demonstração, mudança de status, cancelamento, reabertura do banco, restrições das referências externas e bloqueio de origem externa. Com Node.js instalado, execute `node test_whatsapp.js`, `node test_interface.js`, `node test_menu.js`, `node test_cash_ui.js` e `node test_pending_ui.js` para conferir o formato do link manual, as interfaces, o envio fictício do cardápio e a recuperação de operações de caixa em ambiente simulado. Não substituem teste em PostgreSQL, de segurança, homologação funcional completa, teste real de WhatsApp ou teste da impressora.
