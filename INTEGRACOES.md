# Integrações ZUPI — preparação, não conectadas

## Situação atual

- **WhatsApp manual:** no detalhe de um pedido, o botão abre uma conversa `wa.me` para um telefone brasileiro com DDD em formato válido. A pessoa decide se escreve e envia. A verificação é apenas de formato: não garante que o número exista ou tenha WhatsApp. Não há mensagem preenchida nem envio automático.
- **WhatsApp automático:** há um núcleo de cardápio guiado em `guided.py`, testado localmente. No modo demonstração, a área Integrações permite simular a conversa e registrar um pedido fictício no banco de demonstração. Ele monta múltiplos itens, complementos e adicionais, pede endereço e pagamento e exige confirmação; se o valor mudar depois do resumo, solicita nova confirmação. A taxa de entrega é informada no simulador e não é calculada por bairro. A simulação não usa o WhatsApp.
- `whatsapp_adapter.py` contém funções isoladas para verificar assinaturas, ler mensagens de texto e seleção e preparar mensagens conforme formatos documentados pela Meta. São funções testadas com dados fictícios; não abrem endpoints nem fazem chamadas de rede, não guardam credenciais e não estão ligadas ao servidor. **Não há conexão com API oficial, webhook ativo, fila, disparos ou registro de pedidos reais pelo canal.**
- **iFood e aiqfome:** não conectados. Nenhum pedido externo é recebido, aceito, impresso ou sincronizado automaticamente. O formulário de Integrações permite salvar apenas referências não secretas das lojas e telefone. Isso não conecta os serviços; não há botão funcional de conexão ou armazenamento de credenciais.
- Há uma área no sistema que mostra esses estados e duas tabelas reservadas no banco. As tabelas criam restrições de unicidade para referências externas, mas **não implementam integração, sincronização ou prevenção completa de duplicidade**.

## Estrutura reservada

- `integration_order_refs`: fornecedor, referência da loja, ID externo do pedido, ID interno e data de criação. Restrição única por fornecedor, loja e pedido externo.
- `integration_event_refs`: fornecedor, referência da loja, ID externo do evento, data de recebimento e data de processamento. Restrição única por fornecedor, loja e evento externo.
- As tabelas de referências externas não contêm tokens ou payloads e não são acessadas por nenhum conector. O simulador tem tabelas próprias para estado e eventos fictícios e funciona somente no modo demonstração. Cada ambiente precisará de banco separado para demonstração e produção.

## Configuração pretendida pelo dono da loja

O objetivo é permitir que o responsável configure e autorize as integrações na própria área Integrações do ZUPI, com procedimentos oficiais de cada fornecedor e proteção adequada dos segredos. Isso ainda precisa ser implementado: o formulário atual apenas guarda referências e não vincula contas. A possibilidade de usar o número de WhatsApp atual, inclusive junto ao aplicativo existente, depende das regras e da elegibilidade do provedor e deverá ser verificada na implantação. Não há conexão por QR code nesta versão.

## Trabalho obrigatório para ativação futura

1. Implantar servidor online com HTTPS, autenticação, controle de usuários, banco centralizado, backup e armazenamento seguro de segredos. Não tornar público o servidor de demonstração.
2. Obter acesso às APIs oficiais e autorização da loja, observando condições de uso, aprovação e eventual homologação de cada plataforma. O canal de credenciais deverá ser seguro; nunca colocá-las no código, em arquivos de texto, nas mensagens de chat ou na interface atual.
3. Implementar conectores reais, com endpoints e/ou polling específicos de cada plataforma conforme a documentação vigente. Verificar autenticidade das notificações, manter disponibilidade e distinguir produção de testes.
4. Implementar uma fila durável, confirmação de recebimento segundo cada fornecedor, repetição com recuo, conciliação após indisponibilidade, registro de falhas e observabilidade sem expor dados pessoais ou segredos. Tratar eventos fora de ordem, cancelamentos, reenvios e falhas parciais.
5. Usar as referências reservadas numa **transação atômica** para deduplicar por plataforma, loja e ID externo, salvar o pedido, seu histórico e o processamento do evento; cobrir reinício e concorrência. A restrição sozinha não basta.
6. Adequar o modelo de pedidos do ZUPI antes da importação: preservar itens, opções, preço real cobrado, taxas, descontos, meio e situação de pagamento, endereço, origem, ID externo e alterações, sem recalcular os valores externos usando os preços locais. Mapear mudanças e cancelamentos sem alterar status de forma indevida e reconciliar com a plataforma.
7. Implementar sincronização de status somente quando autorizada, com as regras de cada fornecedor, testes em ambiente de homologação, monitoramento e tratamento explícito de divergências. Nenhuma mudança no ZUPI deve ser considerada enviada à plataforma antes de confirmação.
8. Para WhatsApp, integrar o núcleo `guided.py` e as funções de `whatsapp_adapter.py` à API oficial, implementando persistência e tratamento de eventos reais próprios para produção. O fluxo de simulação usa persistência e registro transacional em ambiente fictício, mas não é um conector oficial. Configurar valores reais de entrega antes de receber pedidos. Implementar envio somente com autorização, política da Meta, gestão da janela de atendimento e modelos aprovados quando necessários; armazenar consentimentos e estado de entrega. Notificações podem chegar mais de uma vez e fora de ordem. O botão manual não é uma integração da API.
9. Testar segurança, eventos duplicados, indisponibilidade, cancelamento, valores, canais e impressão com dados fictícios antes de qualquer operação real.

## Referências oficiais

- [iFood Developer — categorias e homologação](https://developer.ifood.com.br/en-US/docs/getting-started/homologation/categories/)
- [iFood Developer — autenticação distribuída](https://developer.ifood.com.br/pt-BR/docs/guides/modules/authentication/distributed/)
- [aiqfome — credenciais no portal de desenvolvedor](https://developer.aiqfome.com/docs/guides/get-started/step-1)
- [aiqfome — guia da API V2](https://aiqfomedev.discourse.group/t/guia-de-transicao-api-v2-aiqfome-impactos-e-mudancas/27)
- [Meta — webhooks WhatsApp](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/overview)
- [Meta — envio de mensagens WhatsApp](https://developers.facebook.com/documentation/business-messaging/whatsapp/messages/send-messages)

Verificar sempre a documentação e as exigências atuais no momento da integração. A disponibilidade do acesso e os custos dependem das plataformas e do serviço contratado.
