"""Proteções para a inclusão e a edição manuais nos oito cadastros."""
import json

import pytest

from simulador import contrato as k
from simulador.banco import Banco


@pytest.mark.parametrize("cad", k.ORDEM)
def test_inclusao_e_edicao_exclusivas(tmp_path, cad, monkeypatch):
    # Mesma hora nas duas conexões. Comparar só o relógio não detectaria a colisão.
    monkeypatch.setattr(k, "agora_utc", lambda: "2026-12-12T12:00:00.000Z")
    arquivo = tmp_path / "edicao.sqlite3"
    with Banco(arquivo) as a, Banco(arquivo) as b:
        linha = {"external_id": "A", "ativo": "1"}
        assert a.gravar_manual(cad, linha, original=None)
        inicial = b.obter(cad, "A")
        assert not b.gravar_manual(cad, dict(linha, ativo="0"), original=None)
        assert a.obter(cad, "A") == inicial

        campo = k.CAMPOS[cad][0].nome
        outra = {**inicial, campo: "alteração concorrente"}
        assert a.gravar_manual(cad, outra, original=inicial)
        assert not b.gravar_manual(cad, dict(inicial, ativo="0"), original=inicial)
        assert b.obter(cad, "A") == dict(outra, alterado_em="2026-12-12T12:00:00.001Z")
        # Mesmo com hora igual, uma alteração externa de outro campo invalida o rascunho.
        with b.con:
            b.con.execute(f"UPDATE {cad} SET alterado_em=? WHERE external_id='A'", (inicial["alterado_em"],))
        assert not a.gravar_manual(cad, dict(inicial, ativo="0"), original=inicial)
        assert a.obter(cad, "A") == outra

        # Atualização externa depois de recarregar. Não recriar uma linha excluída.
        a.excluir(cad, "A")
        assert not b.gravar_manual(cad, outra, original=outra)
        assert b.obter(cad, "A") is None

        a.gravar(cad, linha)
        b.gravar(cad, outra, tocar=False)
        assert a.obter(cad, "A") == outra


def test_codigo_exato_imutavel_e_coluna_legada_nula(tmp_path):
    with Banco(tmp_path / "legado.sqlite3") as banco:
        for i in range(60):
            banco.gravar("vendedor", {"external_id": str(i), "nome": "Z-Vendedor"})
        with banco.con:
            banco.con.execute("INSERT INTO vendedor(external_id, nome) VALUES ('z_%', 'Legado')")
        assert not any(r["external_id"] == "z_%" for r in banco.linhas("vendedor", "z_%", 50))
        original = banco.obter("vendedor", "z_%")
        assert original["filial_external_id"] is None
        assert banco.gravar_manual("vendedor", dict(original, nome="Atualizado"), original)
        atual = banco.obter("vendedor", "z_%")
        assert atual["nome"] == "Atualizado"
        with pytest.raises(ValueError):
            banco.gravar_manual("vendedor", dict(atual, external_id="outro"), atual)
        with pytest.raises(ValueError):
            banco.gravar_manual("vendedor", dict(atual, external_id="  "), None)
        assert banco.obter("vendedor", "z_%") == atual
        assert banco.contar("vendedor") == 61


@pytest.mark.parametrize("campo", ["codigo", "marca_nome"])
@pytest.mark.parametrize("invalido", ["\x00", "\ud800", "\udfff"])
def test_json_com_texto_impossivel_nao_entra_na_grade_no_payload_ou_na_edicao(tmp_path, campo, invalido):
    par = {"codigo": "A", "marca_nome": "Marca"}
    par[campo] += invalido
    texto = json.dumps([par])
    dados = dict(external_id="EXEMPLO", sku="ABC", nome="Exemplo", unidade="UN", referencias_adicionais=texto)
    assert k.valor_exibido("referencias_adicionais", texto) == "Revise as referências adicionais"
    payload, erros = k.para_registro("produto", dados)
    assert "referencias" not in payload
    assert any("referência 4" in erro and invalido not in erro for erro in erros)
    with Banco(tmp_path / "teste.sqlite3") as banco:
        with pytest.raises(ValueError, match="referência 4"):
            banco.gravar_manual("produto", dados, original=None)
        assert not banco.contar("produto")


def test_json_preserva_par_unicode_valido():
    assert k.ler_referencias_adicionais(r'[{"codigo":"A","marca_nome":"\ud83c\udfc1"}]') == [
        {"codigo": "A", "marca_nome": "🏁"},
    ]
