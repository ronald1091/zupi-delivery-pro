# Fiscal — Minas Gerais

## Situação atual

**Nenhuma nota ou cupom fiscal é emitido nesta versão.** Não existe emissor fiscal integrado, autorização da SEF, DANFE, envio automático, transmissão em contingência ou cancelamento fiscal. O comprovante de pedido gerado para impressão **não é documento fiscal**.

Na demonstração, passar um pedido para `COM MOTOBOY` apenas cria uma pendência marcada como **não emitido** na tela Fiscal. Ela não é fila de transmissão e não deve ser usada para despachar mercadorias reais. Fora do modo demonstração, essa transição está bloqueada até existir um fluxo fiscal seguro e homologado.

## Por que precisamos confirmar o documento

A SEF-MG descreve a NFC-e, modelo 65, como documento de varejo em determinadas operações de entrega, mas **veda a emissão de NFC-e em operações de venda pela internet caracterizadas como comércio eletrônico**. A regra e o enquadramento de cada canal de venda da ZUPI devem ser confirmados com o contador ou por consulta à SEF-MG: não presumir que todos os pedidos possam usar o mesmo documento.

A SEF informa que, nas condições descritas, a autorização do documento antecede o fato gerador e que o DANFE deve ser tratado antes da circulação da mercadoria. Não se deve depender de uma emissão iniciada só depois da saída do motoboy. Confirmar também a forma correta de acompanhar a mercadoria e eventuais procedimentos de contingência.

Fontes oficiais:

- [SEF-MG — perguntas frequentes sobre NFC-e, vedações e requisitos](https://portalsped.fazenda.mg.gov.br/spedmg/nfce/Perguntas-Frequentes/respostas_i/)
- [Nota Fiscal Mineira — documentos fiscais e DANFE](https://notafiscalmineira.fazenda.mg.gov.br/o-programa/duvidas-frequentes/sobre-os-documentos-fiscais/)
- [SEF-MG — credenciamento para NFC-e](https://portalsped.fazenda.mg.gov.br/spedmg/nfce/credenciamento/)
- [Serviço de consulta à legislação tributária em MG](https://www.mg.gov.br/servico/formular-consultas-sobre-aplicacao-da-legislacao-tributaria)

## Antes de automatizar de verdade

1. Confirmar com contador os modelos por canal, município, natureza da operação e regime da empresa; validar o momento da emissão e a documentação para circulação.
2. Identificar ou escolher emissor/API compatível com os modelos aplicáveis, verificar custos, suporte e responsabilidades. Checar o credenciamento, certificado e demais requisitos sem compartilhar credenciais no chat.
3. Cadastrar os dados fiscais exigidos e completar identificação do destinatário quando aplicável; os dados atuais dos pedidos e produtos são insuficientes para emitir.
4. Implementar credenciais em armazenamento seguro, homologação, prevenção de duplicidade, rejeições, contingência, consulta de autorização, cancelamento e guarda dos documentos.
5. Confirmar a autorização ou contingência legalmente aplicável antes de liberar saída, e testar a emissão e impressão reais em ambiente homologado.
