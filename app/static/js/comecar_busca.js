/* A busca inicial roda no servidor e pode levar minutos.

   Sem esse aviso o clique em "Autorizar e buscar" parece não ter feito nada:
   a página fica parada enquanto a busca é criada. Aqui o botão conta que a
   busca começou e a tela seguinte (Revisão) mostra o andamento. */
(function () {
  "use strict";

  var form = document.querySelector("[data-form-comecar]");
  if (!form) return;

  var botao = form.querySelector("button[type='submit']");
  var aviso = form.querySelector("[data-comecar-aviso]");

  form.addEventListener("submit", function () {
    if (typeof form.checkValidity === "function" && !form.checkValidity()) return;
    if (botao) {
      botao.disabled = true;
      botao.textContent = "Começando a busca…";
    }
    if (aviso) aviso.hidden = false;
  });
})();
