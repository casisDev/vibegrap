# Histórico de versões

<!-- Ao publicar, crie a tag vX.Y.Z com o mesmo número desta primeira seção (veja CONTRIBUTING.md → Publicar uma versão). -->

## [2.6.1]

- **“Processando” agora mostra o que está acontecendo:** a etapa (por exemplo, a conversão para WhatsApp) aparece com **porcentagem e tempo decorrido**, em vez de um rótulo parado. A conversão de vídeos longos continua trabalhando — agora dá para acompanhar e cancelar.
- **Limite de velocidade dividido:** com 2 ou 3 downloads ao mesmo tempo, o limite configurado é repartido entre eles, então a soma respeita o valor (antes cada um usava o limite inteiro).
- **Mudar os downloads simultâneos vale na hora:** com a fila já rodando, aumentar o número começa mais um download imediatamente; diminuir vale para a próxima fila.
- Corrigido: a fila lia a preferência de simultaneidade de dentro da thread de download, o que podia travá-la em alguns casos.

## [2.6.0]

- **Downloads simultâneos:** em Configurações, escolha **1, 2 ou 3** downloads ao mesmo tempo. A velocidade no painel é a soma de todos, e o resumo só aparece quando o último terminar. **Cancelar** continua parando a fila inteira; o **✕** interrompe só o item escolhido.
- **Buscar no YouTube:** no cartão do link, procure pelo nome e clique em um dos 10 primeiros resultados — o link vai para a análise e segue o fluxo normal.
- **Filtro de data em canais e playlists:** campos “Só publicados” de/até (`AAAA-MM-DD`).
- **Conversor local:** em Ferramentas, converte vídeos que já estão no computador para MP4 H.264/AAC (e completa o que o WhatsApp exige).
- **Bandeja (Windows):** minimizar para a bandeja, com menu **Abrir** e **Sair**.
- **Menu de pastas do Windows:** “Baixar com VibeGrap” no botão direito de uma pasta abre o programa já com ela como destino.
- **Som ao terminar:** liga/desliga nas Configurações.
- **Reordenar a fila:** setas **↑ ↓** nos itens que ainda estão aguardando (a ordem vale para o próximo início e para os downloads simultâneos).
- **Normalizar volume (loudnorm):** opção para deixar os áudios no mesmo nível (só na conversão de áudio).
- **Exportar/importar configurações:** backup em JSON, útil para trocar de computador.

## [2.5.0]

- **Cancelar agora interrompe de verdade:** o pedido é tratado pelo yt-dlp como cancelamento (não vira erro de rede nem nova tentativa), vale também durante a junção/conversão e o botão mostra "Cancelando…" na hora.
- **O ✕ do cartão também interrompe:** clicar no X de um item que está baixando para só aquele item — a fila segue para os próximos — e o cartão sai assim que ele para.

## [2.4.0]

- **Desligar ou suspender ao terminar:** em Configurações, escolha o que fazer quando a fila acabar. Antes de desligar aparece uma contagem de 60 segundos com **Cancelar**; começar outra fila também cancela. Só age se pelo menos um download terminou bem.

## [2.3.0]

- **Tela mais limpa:** o painel de progresso agora só aparece em **Novo download** e **Fila**, e fica compacto (só a linha de status) quando nada está sendo baixado.
- **Faixas de áudio só quando importam:** a lista só aparece se o vídeo tiver mais de uma faixa. Em playlists o cartão mostra só o idioma preferido, sem uma lista vazia.
- **“Adicionar à fila” foi para o cartão do link**, junto de “Vários links…”. O rodapé ficou com o essencial: pasta de destino e **Baixar agora**.
- **Barra lateral mais discreta:** logo menor e uma barrinha vermelha marcando a aba aberta.
- **Conteúdo centralizado com largura máxima:** em monitores grandes as telas não esticam mais de ponta a ponta.
- **Fila e histórico vazios viram um convite**, com botão **Novo download**, em vez de um aviso solto no meio da tela.
- **Janelas estreitas:** o título do vídeo e os avisos longos quebram linha em vez de aparecerem cortados.

## [2.2.4]

- **Ajuda com cookies dentro do programa:** em Configurações, o aviso embaixo de “Cookies do navegador” agora diz na hora se o navegador escolhido deixa o yt-dlp ler os cookies (Firefox sim; Chrome, Edge e Brave novos são protegidos por DPAPI) e o que fazer em cada caso.
- **“Testar acesso ao site”:** botão em Configurações que tenta ler o link com os cookies atuais e diz, em português, se o site liberou — incluindo a nova tentativa como navegador no Facebook.
- **“Como exportar cookies.txt”:** passo a passo completo dentro do programa, com botões para abrir a extensão “Get cookies.txt LOCALLY” no Chrome/Edge ou no Firefox.

## [2.2.3]

- O link colado agora é arrumado antes de usar: tira parâmetros de rastreamento (`fbclid`, `mibextid`, `si`, `utm_*`...), aspas e pontuação, e encontra o endereço mesmo quando você cola o texto junto.
- Facebook: quando o site recusa o acesso (`Cannot parse data`), o programa tenta de novo se passando por um navegador (Firefox), que é o que resolve muitos vídeos por lá. Se continuar, a mensagem explica que pode ser login/restrição de idade e indica os cookies do navegador.
- Mensagens de erro melhores para sites que exigem login (Vimeo, Facebook, X...) e para o 403 causado por VPN/proxy, com o caminho para resolver em cada caso.

## [2.2.2]

- Aviso claro quando o navegador (Chrome, Brave ou Edge novos) não deixa ler os cookies por causa da criptografia DPAPI, com o passo a passo para usar um arquivo cookies.txt.
- Corrigido: analisar um link depois de outro podia travar a tela em "Analisando o link…" e registrar `image "pyimage…" doesn't exist` no Registro. Agora a miniatura é limpa sem deixar uma imagem apagada, erros internos avisam e destravam o botão, e respostas de análises antigas são ignoradas.
- Vídeo em **MP4** agora sai em **H.264 + AAC**, o padrão que o WhatsApp, TVs e celulares aceitam: converte HEVC/VP9/AV1 e áudio HE-AAC quando preciso e acrescenta uma faixa silenciosa em vídeos mudos (o que costuma fazer o WhatsApp recusar arquivos baixados do Instagram). Em MKV/WEBM o codec original é mantido.
- TikTok: instalado o suporte a *impersonation* (`curl_cffi`) que o yt-dlp usa para passar pela verificação do site; novos avisos explicam o que fazer quando o TikTok ou o Instagram recusam o link (atualizar o yt-dlp, usar cookies do navegador).

## [2.2.1]

- Corrigido: com "Pasta própria para playlists" ligado, os vídeos da playlist agora vão para uma subpasta com o nome dela (antes o nome virava `Lista⧸Vídeo.mp4`, tudo solto na pasta de destino).
- Histórico bem mais rápido: a lista aparece em lotes de 12 itens, com o botão "Mostrar mais", em vez de montar tudo de uma vez.
- As abas são montadas só quando abertas: o programa abre mais rápido e trocar de aba ficou mais leve.
- Com a janela minimizada nada é redesenhado; a fila e o histórico se atualizam de uma vez quando você volta.

## [2.2.0]

- Playlists: digite os itens que quer baixar, como `1-10`, `1, 2, 3` ou `1-5, 8, 12-`. Eles são marcados na lista e você ainda pode ajustar com o clique.
- Interruptor "Extrair só o áudio de todos os itens" na aba Playlist, para baixar a playlist como áudio em lote.
- Mostra quantos itens estão selecionados e avisa quando um número está fora da playlist.

## [2.1.1]

- Mudança do logo e icone

## [2.1.0]

- Atualização leve: o botão de atualizar baixa só o que mudou (pacote pequeno, conferido por hash) em vez do instalador inteiro.
- Se a atualização leve não for possível, o programa usa o instalador completo sozinho.
- O status "Concluído" na fila deixou de ser verde, para manter a paleta vermelho, branco e preto.
- README com a seção de capturas de tela e explicação das atualizações.

## [2.0.0]

- Primeira versão com o nome **VibeGrap**, programa de vibe coding por casisDev.
- Visual novo em vermelho, branco e preto, com tema claro e escuro.
- Escolha da faixa de áudio, legendas, playlists com trecho, fila e progresso total.
- Histórico de downloads com busca e aviso ao terminar.
- Erros do yt-dlp explicados em português.
- yt-dlp se atualiza sozinho, conferindo o hash oficial.
- Botão de atualização do programa pelo GitHub Releases.
