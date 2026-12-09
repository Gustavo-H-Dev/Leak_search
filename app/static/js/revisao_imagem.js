/* Decisão do card com imagem (na fila única): salva sem recarregar e usa o
   mesmo "Desfazer" da revisão. */
(function () {
  "use strict";

  var barra = document.getElementById("revisao-desfazer");
  var texto = document.getElementById("revisao-desfazer-texto");
  var anteriores = document.getElementById("revisao-anteriores");
  var rejeicoes = document.getElementById("revisao-rejeicoes");
  var faixas = document.getElementById("revisao-faixas");
  var imagemUndo = document.getElementById("revisao-imagem-undo");
  var fechar = document.getElementById("revisao-desfazer-fechar");
  var temporizador = null;

  function esconder() {
    if (!barra) return;
    barra.hidden = true;
    if (temporizador) {
      clearTimeout(temporizador);
      temporizador = null;
    }
  }

  function mostrar(dados) {
    if (!barra || !anteriores || !rejeicoes || !faixas) return;
    anteriores.value = JSON.stringify(dados.anteriores || {});
    rejeicoes.value = JSON.stringify(dados.rejeicoes || []);
    faixas.value = JSON.stringify(dados.faixas_anteriores || {});
    if (imagemUndo) imagemUndo.value = "1";
    if (texto) {
      texto.textContent = dados.mensagem || "Revisão salva. Dá para desfazer por 5 segundos.";
    }
    barra.hidden = false;
    barra.scrollIntoView({ block: "nearest", behavior: "smooth" });
    if (temporizador) clearTimeout(temporizador);
    temporizador = setTimeout(esconder, 5000);
  }

  if (fechar) fechar.addEventListener("click", esconder);

  document.querySelectorAll("form[data-revisao-imagem]").forEach(function (form) {
    // FormData nao inclui o botao que submeteu; guardamos a decisao escolhida
    // para o servidor nao receber o pedido sem "decisao".
    form.querySelectorAll("button[name]").forEach(function (botao) {
      botao.addEventListener("click", function () {
        form.dataset.decisaoEscolhida = botao.value;
      });
    });

    form.addEventListener("submit", async function (evento) {
      evento.preventDefault();
      var artigo = form.closest("[data-item-imagem]");
      var erro = artigo ? artigo.querySelector("[data-erro]") : null;
      var botoes = form.querySelectorAll("button");
      botoes.forEach(function (botao) { botao.disabled = true; });
      if (erro) erro.textContent = "";
      var corpo = new FormData(form);
      var enviado = evento.submitter || null;
      if (enviado && enviado.name) {
        corpo.append(enviado.name, enviado.value);
      } else if (!corpo.get("decisao") && form.dataset.decisaoEscolhida) {
        corpo.append("decisao", form.dataset.decisaoEscolhida);
      }
      try {
        var resposta = await fetch(form.action, {
          method: "POST",
          headers: { Accept: "application/json" },
          body: corpo,
          credentials: "same-origin"
        });
        var dados = await resposta.json().catch(function () { return {}; });
        if (!resposta.ok || !dados.ok) {
          throw new Error(dados.erro || "Não foi possível salvar agora.");
        }
        if (artigo) artigo.remove();
        mostrar(dados);
        if (!document.querySelector("[data-card-revisao]")) {
          window.setTimeout(function () { window.location.reload(); }, 600);
        }
      } catch (falha) {
        botoes.forEach(function (botao) { botao.disabled = false; });
        if (erro) erro.textContent = falha.message || "Não foi possível salvar agora.";
      }
    });
  });
})();
