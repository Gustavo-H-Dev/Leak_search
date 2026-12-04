/* Prévia das consultas da estratégia de busca.
 *
 * O formulário inteiro é enviado como form-urlencoded para a rota de prévia;
 * o servidor lê os mesmos campos do salvar, então a prévia nunca diverge da
 * configuração que seria gravada.
 */
(function () {
  const form = document.getElementById("form-estrategia");
  const lista = document.getElementById("previa-lista");
  const total = document.getElementById("previa-total");
  const botao = document.getElementById("previa-atualizar");
  if (!form || !lista) return;

  const meta = document.querySelector('meta[name="csrf-token"]');
  const token = meta ? meta.content : "";
  let espera = null;

  function desenhar(dados) {
    lista.innerHTML = "";
    for (const item of dados.consultas || []) {
      const linha = document.createElement("li");
      linha.className = "ds-lista__item";

      const caixa = document.createElement("div");
      caixa.className = "min-w-0";
      const codigo = document.createElement("code");
      codigo.className = "break-all";
      codigo.textContent = item.consulta;
      caixa.appendChild(codigo);

      const selo = document.createElement("span");
      selo.className = "ds-badge ds-badge--neutro";
      selo.textContent = item.modelo;

      linha.appendChild(caixa);
      linha.appendChild(selo);
      lista.appendChild(linha);
    }
    if (total) {
      total.textContent = dados.total
        ? dados.total + " consulta(s) para o exemplo."
        : "Nenhuma consulta com esta configuração.";
    }
  }

  async function atualizar() {
    if (botao) {
      botao.disabled = true;
      botao.textContent = "Atualizando…";
    }
    try {
      const corpo = new URLSearchParams(new FormData(form)).toString();
      const resposta = await fetch("/admin/estrategias/previa", {
        method: "POST",
        headers: {
          "X-CSRFToken": token,
          "Content-Type": "application/x-www-form-urlencoded",
        },
        body: corpo,
      });
      if (!resposta.ok) throw new Error(String(resposta.status));
      desenhar(await resposta.json());
    } catch (erro) {
      if (total) total.textContent = "Não foi possível atualizar a prévia agora.";
    } finally {
      if (botao) {
        botao.disabled = false;
        botao.textContent = "Atualizar prévia";
      }
    }
  }

  if (botao) botao.addEventListener("click", atualizar);
  form.addEventListener("input", function () {
    clearTimeout(espera);
    espera = setTimeout(atualizar, 500);
  });
})();
