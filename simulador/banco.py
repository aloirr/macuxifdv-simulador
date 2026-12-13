"""Banco simulado do cliente: SQLite num arquivo só, uma tabela por cadastro, com as colunas do CSV.

- Importar a pasta `mockup-data/`: cada `<cadastro>.csv` entra na tabela do mesmo nome. Linha nova ou alterada ganha
  `alterado_em` de agora (é o que faz ela entrar no próximo delta); linha igual não muda.
- O delta para o ERP é tudo com (`alterado_em`, `external_id`) depois do cursor que o próprio ERP devolveu.
- Mão dupla (ADR 0027): tabelas `pedidos_erp`, `pre_cadastros_erp`, `notas_fiscais_erp` e `cursores_recebimento`
  guardam os registros recebidos da API REST `/v1/...` do Macuxi ERP.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Callable, Iterable

from . import contrato as k


# Colunas que bases e CSV antigos podem não ter: entram por ALTER TABLE, e o CSV sem o cabeçalho delas não apaga o que já está gravado.
CAMPOS_OPCIONAIS = {
    "filial": ["regime_pis_cofins", "minimo_cif_cents", "minimo_faturamento_cents", "modalidade_frete_padrao"],
    "prazo_pagamento": ["valor_minimo_cents"],
    "produto": ["caixa_master_unidade", "caixa_master_quantidade", "caixa_master_ean",
                "cest", "arvore_catalogo", "categoria", "marca_codigo", "aplicacao", "oferece_junto",
                "desconto_maximo_pct", "etiquetas", "similares",
                *[f"referencia_{i}" for i in range(1, k.MAX_REFERENCIAS + 1)], *[f"marca_referencia_{i}" for i in range(1, k.MAX_REFERENCIAS + 1)]],
    "preco": ["unidade"],
    "estoque": ["previsao_chegada_em", "oc_numero", "oc_quantidade_escala4"],
    "cliente": [
        *[c.nome for c in k.CAMPOS["cliente"] if c.nome.startswith("endereco_")],
        "tabela_preco_external_id", "credito_disponivel_cents", "credito_devolucao_cents", "inscricao_suframa",
        "telefone", "email", "latitude", "longitude", "observacao",
        "restringir_categorias", "categorias_liberadas",
    ],
}

COLUNAS_HISTORICO_EXTRAS: tuple[tuple[str, str], ...] = (
    ("operacao", "TEXT DEFAULT 'lote'"),
    ("recurso_rest", "TEXT DEFAULT ''"),
    ("http_status", "INTEGER"),
)

TABELAS_RECEBIDOS = ("pedidos_erp", "pre_cadastros_erp", "notas_fiscais_erp", "titulos_erp")
CAMPOS_SENSIVEIS_RESUMO = {"documento", "cpf", "cnpj", "cpf_cnpj", "telefone", "celular", "email", "chave_api", "authorization"}


def _q(nome: str) -> str:
    return '"' + nome.replace('"', '""') + '"'


def _mascarar_documento(valor: str | None) -> str:
    """Mascara CPF/CNPJ preservando apenas os 4 dígitos finais quando um documento cru vier no retorno."""
    texto = (valor or "").strip()
    if not texto:
        return ""
    if "*" in texto or "•" in texto:
        return texto
    digitos = re.sub(r"\D", "", texto)
    if len(digitos) >= 4:
        return "***" + digitos[-4:]
    return "***"


def _sanitizar_resumo(valor: object) -> object:
    if isinstance(valor, dict):
        return {
            chave: _sanitizar_resumo(val)
            for chave, val in valor.items()
            if str(chave).lower() not in CAMPOS_SENSIVEIS_RESUMO
        }
    if isinstance(valor, (list, tuple)):
        return [_sanitizar_resumo(v) for v in valor]
    return valor


def _resumo_seguro(item: dict) -> str:
    return json.dumps(_sanitizar_resumo(item), ensure_ascii=False)


def _int_ou_none(valor: object) -> int | None:
    if valor is None or valor == "":
        return None
    if isinstance(valor, bool):
        return 1 if valor else 0
    try:
        return int(valor)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class EnvioLote:
    chave: str
    impressao: str
    corpo: dict | None
    lote_id: str | None = None
    recusado: bool = False


class Banco:
    @classmethod
    def abrir_perfil(
        cls, pasta: Path, perfil: str, destino_legado: str | None = None, rascunho: Path | None = None,
    ) -> Banco:
        pasta_perfil = pasta / "perfis" / perfil
        pasta_perfil.mkdir(parents=True, exist_ok=True)
        legado = pasta / "banco_cliente.sqlite3"
        caminho = pasta_perfil / legado.name
        origens = []
        if rascunho:
            origens.append((rascunho, set()))
        if destino_legado:
            origens.append((legado, {destino_legado}))
        for arquivo, destinos_esperados in origens:
            if caminho.exists() or not arquivo.is_file():
                continue
            with TemporaryDirectory(dir=pasta_perfil) as tmp:
                copia = Path(tmp) / legado.name
                with closing(sqlite3.connect(arquivo.resolve().as_uri() + "?mode=ro", uri=True)) as origem:
                    with closing(sqlite3.connect(copia)) as snapshot:
                        origem.backup(snapshot)
                        destinos = set()
                        for tabela in ("cursores_recebimento", "envios_lotes"):
                            if snapshot.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tabela,)).fetchone():
                                destinos.update(row[0] for row in snapshot.execute(f"SELECT DISTINCT destino FROM {tabela}"))
                        if arquivo == rascunho and not any(
                            snapshot.execute(f"SELECT 1 FROM {cad} LIMIT 1").fetchone() for cad in k.ORDEM
                        ):
                            continue
                # O rascunho deve conter apenas cadastros locais. O legado precisa comprovar seu destino.
                if destinos == destinos_esperados:
                    if arquivo == rascunho:
                        # Um rascunho só pode ser adotado por um perfil, mesmo se a origem reutilizar o conector.
                        marcador = arquivo.with_name("perfil_confirmado.txt")
                        candidato = Path(tmp) / marcador.name
                        candidato.write_text(perfil, encoding="utf-8")
                        try:
                            os.link(candidato, marcador)
                        except FileExistsError:
                            pass
                        if marcador.read_text(encoding="utf-8") != perfil:
                            continue
                    try:
                        os.link(copia, caminho)
                    except FileExistsError:
                        pass  # Outra instância já inicializou este perfil.
        return cls(caminho)

    def __init__(self, caminho: str | Path, inicializar: bool = True):
        self.caminho = str(caminho)
        self.con = sqlite3.connect(self.caminho, timeout=15.0, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA busy_timeout = 15000")
        if self.caminho != ":memory:":
            try:
                self.con.execute("PRAGMA journal_mode = WAL")
                self.con.execute("PRAGMA synchronous = NORMAL")
            except sqlite3.OperationalError:
                pass
        if inicializar:
            self._criar()

    def close(self) -> None:
        try:
            self.con.close()
        except Exception:  # noqa: BLE001
            pass

    def __enter__(self) -> "Banco":
        return self

    def __exit__(self, _exc_type, _exc, _tb) -> None:
        self.close()

    def _criar(self) -> None:
        with self.con:
            # Serializa a leitura do esquema e a migração ao abrir a mesma base.
            self.con.execute("BEGIN IMMEDIATE")
            for cad in k.ORDEM:
                cols = ", ".join(f"{_q(c)} TEXT" for c in k.colunas(cad) if c != "external_id")
                self.con.execute(f"CREATE TABLE IF NOT EXISTS {cad} (external_id TEXT PRIMARY KEY, {cols})")
                self.con.execute(f"CREATE INDEX IF NOT EXISTS ix_{cad}_delta ON {cad}(alterado_em, external_id)")
            for cad, campos in CAMPOS_OPCIONAIS.items():
                colunas = {r["name"] for r in self.con.execute(f"PRAGMA table_info({_q(cad)})")}
                for campo in campos:
                    if campo not in colunas:
                        self.con.execute(f"ALTER TABLE {_q(cad)} ADD COLUMN {_q(campo)} TEXT")
            self.con.execute(
                "CREATE TABLE IF NOT EXISTS historico (em TEXT, cadastro TEXT, lote_id TEXT, status TEXT, recebidas INT, novas INT,"
                " atualizadas INT, inalteradas INT, obsoletas INT, com_erro INT, detalhe TEXT,"
                " operacao TEXT DEFAULT 'lote', recurso_rest TEXT DEFAULT '', http_status INTEGER)"
            )
            colunas_hist = {r["name"] for r in self.con.execute("PRAGMA table_info(historico)")}
            for nome_col, definicao in COLUNAS_HISTORICO_EXTRAS:
                if nome_col not in colunas_hist:
                    self.con.execute(f"ALTER TABLE historico ADD COLUMN {_q(nome_col)} {definicao}")
            self.con.execute("CREATE TABLE IF NOT EXISTS erros_linha (lote_id TEXT, cadastro TEXT, external_id TEXT, campo TEXT, codigo TEXT, mensagem TEXT)")
            self.con.execute("""CREATE TABLE IF NOT EXISTS envios_lotes (
                destino TEXT NOT NULL, cadastro TEXT NOT NULL, chave TEXT NOT NULL, impressao TEXT NOT NULL,
                corpo TEXT, lote_id TEXT, recusado INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (destino, cadastro)
            )""")
            # Tabelas aditivas de retorno do ERP (ADR 0027 — mão dupla)
            self.con.execute("""CREATE TABLE IF NOT EXISTS pedidos_erp (
                id TEXT PRIMARY KEY, external_id TEXT, numero_erp TEXT, cliente_external_id TEXT,
                filial_external_id TEXT, status TEXT, total_cents INTEGER, ambiente TEXT,
                atualizado_em TEXT, deletado_em TEXT, resumo_json TEXT
            )""")
            self.con.execute("""CREATE TABLE IF NOT EXISTS pre_cadastros_erp (
                id TEXT PRIMARY KEY, external_id TEXT, razao_social TEXT, documento_mascarado TEXT,
                vendedor_external_id TEXT, status TEXT, motivo_codigo TEXT,
                atualizado_em TEXT, deletado_em TEXT, resumo_json TEXT
            )""")
            self.con.execute("""CREATE TABLE IF NOT EXISTS notas_fiscais_erp (
                id TEXT PRIMARY KEY, pedido_id TEXT, numero TEXT, serie TEXT, chave TEXT, status TEXT,
                ambiente TEXT, conta_como_real INTEGER, valor_total_cents INTEGER,
                emitida_em TEXT, atualizado_em TEXT, resumo_json TEXT
            )""")
            self.con.execute("""CREATE TABLE IF NOT EXISTS titulos_erp (
                id TEXT PRIMARY KEY, external_id TEXT, nota_id TEXT, parcela INTEGER,
                total_parcelas INTEGER, vencimento TEXT, valor_cents INTEGER, saldo_cents INTEGER,
                status TEXT, ambiente TEXT, conta_como_real INTEGER,
                atualizado_em TEXT, deletado_em TEXT, resumo_json TEXT
            )""")
            self.con.execute("""CREATE TABLE IF NOT EXISTS cursores_recebimento (
                destino TEXT NOT NULL, recurso TEXT NOT NULL, watermark TEXT, ultimo_cursor TEXT,
                atualizado_em TEXT, total_recebidos INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (destino, recurso)
            )""")

    # ------------------------------------------------------------------------------------------------ leitura e edição
    def contar(self, cad: str) -> int:
        return self.con.execute(f"SELECT count(*) FROM {cad}").fetchone()[0]

    def linhas(self, cad: str, filtro: str = "", limite: int = 500) -> list[dict]:
        cols = k.colunas(cad)
        if filtro:
            cond = " OR ".join(f"{_q(c)} LIKE ?" for c in cols)
            rs = self.con.execute(f"SELECT * FROM {cad} WHERE {cond} ORDER BY external_id LIMIT ?", [f"%{filtro}%"] * len(cols) + [limite])
        else:
            rs = self.con.execute(f"SELECT * FROM {cad} ORDER BY external_id LIMIT ?", (limite,))
        return [dict(r) for r in rs]

    def gravar(self, cad: str, linha: dict, tocar: bool = True) -> None:
        """Insere ou atualiza uma linha; com `tocar`, marca `alterado_em` agora (entra no próximo envio)."""
        cols = k.colunas(cad)
        dados = {c: ("" if linha.get(c) is None else str(linha.get(c))) for c in cols}
        if tocar or not dados["alterado_em"]:
            dados["alterado_em"] = k.agora_utc()
        if not dados["ativo"]:
            dados["ativo"] = "1"
        marcas = ", ".join("?" for _ in cols)
        upd = ", ".join(f"{_q(c)}=excluded.{_q(c)}" for c in cols if c != "external_id")
        self.con.execute(f"INSERT INTO {cad} ({', '.join(map(_q, cols))}) VALUES ({marcas}) ON CONFLICT(external_id) DO UPDATE SET {upd}", [dados[c] for c in cols])
        self.con.commit()

    def inativar(self, cad: str, external_id: str) -> None:
        self.con.execute(f"UPDATE {cad} SET ativo='0', alterado_em=? WHERE external_id=?", (k.agora_utc(), external_id))
        self.con.commit()

    def excluir(self, cad: str, external_id: str) -> None:
        self.con.execute(f"DELETE FROM {cad} WHERE external_id=?", (external_id,))
        self.con.commit()

    def limpar_cadastros(self) -> None:
        """Zera todos os cadastros locais e os lotes em voo/cursores locais (útil antes de uma recarga completa)."""
        with self.con:
            for cad in reversed(k.ORDEM):
                self.con.execute(f"DELETE FROM {cad}")
            self.con.execute("DELETE FROM envios_lotes")
            self.con.execute("DELETE FROM cursores_recebimento")

    def tem_estado_sincronizacao(self) -> bool:
        """Retorna True se houver lotes em voo, cursores ou retornos de sincronizações anteriores no SQLite."""
        tabelas = (
            "envios_lotes",
            "cursores_recebimento",
            "pedidos_erp",
            "pre_cadastros_erp",
            "notas_fiscais_erp",
            "titulos_erp",
        )
        return any(self.con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] > 0 for t in tabelas)

    def reiniciar_sincronizacao(self, limpar_historico: bool = False) -> dict[str, int]:
        """Limpa cursores, lotes pendentes e retornos do ERP (nova VM/banco), preservando os 8 cadastros locais."""
        tabelas = [
            "envios_lotes",
            "cursores_recebimento",
            "pedidos_erp",
            "pre_cadastros_erp",
            "notas_fiscais_erp",
            "titulos_erp",
        ]
        if limpar_historico:
            tabelas.extend(["erros_linha", "historico"])
        removidos: dict[str, int] = {}
        with self.con:
            for t in tabelas:
                cur = self.con.execute(f"DELETE FROM {t}")
                removidos[t] = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
        return removidos

    # ------------------------------------------------------------------------------------------------- CSV / Lote em memória
    def importar_linhas(self, cad: str, linhas: Iterable[dict[str, str]], cabecalho: set[str] | None = None) -> dict:
        """Upsert de linhas em memória com controle de delta: devolve contagens (novas, alteradas, iguais, ignoradas)."""
        cols = k.colunas(cad)
        if cabecalho is not None:
            cols = [c for c in cols if c not in CAMPOS_OPCIONAIS.get(cad, []) or c in cabecalho]
        c = {"novas": 0, "alteradas": 0, "iguais": 0, "ignoradas": 0}
        atuais = {r["external_id"]: dict(r) for r in self.con.execute(f"SELECT * FROM {cad}")}
        agora = k.agora_utc()
        lote = []
        vistos: dict[str, int] = {}
        for bruta in linhas:
            linha = {(a or "").strip(): ("" if b is None else str(b)).strip() for a, b in bruta.items() if a}
            ext = linha.get("external_id", "")
            if not ext:
                c["ignoradas"] += 1
                continue
            novo = {col: linha.get(col, "") for col in cols}
            if not novo["ativo"]:
                novo["ativo"] = "1"
            velho = atuais.get(ext)
            if velho and all((velho.get(col) or "") == novo[col] for col in cols if col != "alterado_em"):
                c["iguais"] += 1
                continue
            if ext in vistos:
                lote[vistos[ext]] = [novo[col] for col in cols]
                continue
            c["alteradas" if velho else "novas"] += 1
            if velho or not novo["alterado_em"]:
                novo["alterado_em"] = agora
            vistos[ext] = len(lote)
            lote.append([novo[col] for col in cols])
        if lote:
            marcas = ", ".join("?" for _ in cols)
            upd = ", ".join(f"{_q(x)}=excluded.{_q(x)}" for x in cols if x != "external_id")
            self.con.executemany(
                f"INSERT INTO {cad} ({', '.join(map(_q, cols))}) VALUES ({marcas}) ON CONFLICT(external_id) DO UPDATE SET {upd}",
                lote,
            )
            self.con.commit()
        return c

    def importar_csv(self, cad: str, arquivo: Path) -> dict:
        """Upsert do CSV: devolve contagens (novas, alteradas, iguais, ignoradas)."""
        texto = arquivo.read_text(encoding="utf-8-sig")
        sep = ";" if texto.split("\n", 1)[0].count(";") >= texto.split("\n", 1)[0].count(",") else ","
        leitor = csv.DictReader(io.StringIO(texto), delimiter=sep)
        cabecalho = {c.strip() for c in leitor.fieldnames or ()}
        return self.importar_linhas(cad, leitor, cabecalho=cabecalho)

    def importar_pasta(self, pasta: Path) -> dict[str, dict]:
        res = {}
        for cad in k.ORDEM:
            arq = Path(pasta) / f"{cad}.csv"
            if arq.exists():
                res[cad] = self.importar_csv(cad, arq)
        return res

    def detectar_base_legada(self) -> list[str]:
        """Detecta dados no SQLite oriundos de versões antigas (ex.: preços sem unidade ou clientes sem endereço)."""
        avisos: list[str] = []
        sem_un = self.con.execute(
            "SELECT count(*) FROM preco WHERE trim(coalesce(unidade, '')) = ''"
        ).fetchone()[0]
        if sem_un:
            avisos.append(f"{sem_un} preço(s) sem unidade")
        sem_end = self.con.execute(
            "SELECT count(*) FROM cliente WHERE trim(coalesce(endereco_principal_logradouro, '')) = '' "
            "OR trim(coalesce(endereco_principal_cep, '')) = ''"
        ).fetchone()[0]
        if sem_end:
            avisos.append(f"{sem_end} cliente(s) sem endereço principal")
        return avisos

    def exportar_csv(self, cad: str, arquivo: Path) -> int:
        cols = k.colunas(cad)
        with open(arquivo, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow(cols)
            n = 0
            for r in self.con.execute(f"SELECT {', '.join(map(_q, cols))} FROM {cad} ORDER BY external_id"):
                w.writerow(list(r))
                n += 1
        return n

    # ------------------------------------------------------------------------------------------------- delta
    def delta(self, cad: str, cursor: dict | None, limite: int = k.LIMITE_REGISTROS_LOTE) -> list[dict]:
        if cursor:
            rs = self.con.execute(f"SELECT * FROM {cad} WHERE (alterado_em > ?) OR (alterado_em = ? AND external_id > ?) ORDER BY alterado_em, external_id LIMIT ?",
                                  (cursor["alterado_em"], cursor["alterado_em"], cursor["external_id"], limite))
        else:
            rs = self.con.execute(f"SELECT * FROM {cad} ORDER BY alterado_em, external_id LIMIT ?", (limite,))
        return [dict(r) for r in rs]

    def pendentes(self, cad: str, cursor: dict | None) -> int:
        if cursor:
            return self.con.execute(f"SELECT count(*) FROM {cad} WHERE (alterado_em > ?) OR (alterado_em = ? AND external_id > ?)",
                                    (cursor["alterado_em"], cursor["alterado_em"], cursor["external_id"])).fetchone()[0]
        return self.contar(cad)

    def grupo_do_deposito(self, external_id: str) -> list[dict]:
        """Mesma foto da carga para uma única chave de filial e produto."""
        return [dict(linha) for linha in self.con.execute(
            """SELECT e.* FROM estoque e JOIN estoque alvo ON alvo.external_id = ?
                 AND trim(e.filial_external_id) = trim(alvo.filial_external_id)
                 AND trim(e.produto_external_id) = trim(alvo.produto_external_id)
               ORDER BY e.alterado_em, e.external_id""", (external_id,)
        )]

    def grupos_estoque(self, cursor: dict | None) -> list[list[dict]]:
        """Agrupa a foto local por filial e produto, na ordem do último depósito alterado."""
        grupos: dict[tuple[str, str], list[dict]] = {}
        for linha in self.con.execute("SELECT * FROM estoque ORDER BY alterado_em, external_id"):
            par = ((linha["filial_external_id"] or "").strip(), (linha["produto_external_id"] or "").strip())
            grupos.setdefault(par, []).append(dict(linha))
        ordenados = sorted(grupos.values(), key=lambda grupo: (grupo[-1]["alterado_em"], grupo[-1]["external_id"]))
        if cursor is None:
            return ordenados
        marco = (cursor["alterado_em"], cursor["external_id"])
        return [grupo for grupo in ordenados if (grupo[-1]["alterado_em"], grupo[-1]["external_id"]) > marco]

    # ------------------------------------------------------------------------------------------------- recebidos do ERP
    def _validar_tabela_recebidos(self, tabela: str) -> None:
        if tabela not in TABELAS_RECEBIDOS:
            raise ValueError(f"Tabela de recebimento inválida: {tabela}")

    def gravar_recebidos(self, tabela: str, itens: list[dict]) -> dict[str, int]:
        """Faz upsert dos registros recebidos do ERP (mão dupla) preservando `deletado_em` quando inativo."""
        self._validar_tabela_recebidos(tabela)
        cont = {"novas": 0, "atualizadas": 0}
        if not itens:
            return cont
        existentes = {r["id"] for r in self.con.execute(f"SELECT id FROM {tabela}")}
        with self.con:
            for item in itens:
                item_id = str(item.get("id") or "").strip()
                if not item_id:
                    continue
                if item_id in existentes:
                    cont["atualizadas"] += 1
                else:
                    cont["novas"] += 1
                    existentes.add(item_id)
                atualizado = str(item.get("updated_at") or item.get("atualizado_em") or "")
                deletado = item.get("deleted_at") or item.get("deletado_em")
                if not deletado and item.get("ativo") is False:
                    deletado = atualizado or k.agora_utc()
                deletado_txt = str(deletado) if deletado else None
                resumo = _resumo_seguro(item)

                if tabela == "pedidos_erp":
                    self.con.execute(
                        """INSERT INTO pedidos_erp
                           (id, external_id, numero_erp, cliente_external_id, filial_external_id, status,
                            total_cents, ambiente, atualizado_em, deletado_em, resumo_json)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                           ON CONFLICT(id) DO UPDATE SET
                            external_id=excluded.external_id, numero_erp=excluded.numero_erp,
                            cliente_external_id=excluded.cliente_external_id, filial_external_id=excluded.filial_external_id,
                            status=excluded.status, total_cents=excluded.total_cents, ambiente=excluded.ambiente,
                            atualizado_em=excluded.atualizado_em, deletado_em=excluded.deletado_em, resumo_json=excluded.resumo_json""",
                        (
                            item_id,
                            item.get("external_id") or "",
                            item.get("numero_erp") or item.get("numero") or "",
                            item.get("cliente_external_id") or item.get("cliente_id") or "",
                            item.get("filial_external_id") or item.get("filial_id") or "",
                            item.get("status") or "",
                            _int_ou_none(item.get("total_cents")),
                            item.get("ambiente") or "",
                            atualizado,
                            deletado_txt,
                            resumo,
                        ),
                    )
                elif tabela == "pre_cadastros_erp":
                    doc_masc = item.get("documento_mascarado") or _mascarar_documento(item.get("documento"))
                    self.con.execute(
                        """INSERT INTO pre_cadastros_erp
                           (id, external_id, razao_social, documento_mascarado, vendedor_external_id,
                            status, motivo_codigo, atualizado_em, deletado_em, resumo_json)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                           ON CONFLICT(id) DO UPDATE SET
                            external_id=excluded.external_id, razao_social=excluded.razao_social,
                            documento_mascarado=excluded.documento_mascarado, vendedor_external_id=excluded.vendedor_external_id,
                            status=excluded.status, motivo_codigo=excluded.motivo_codigo,
                            atualizado_em=excluded.atualizado_em, deletado_em=excluded.deletado_em, resumo_json=excluded.resumo_json""",
                        (
                            item_id,
                            item.get("external_id") or "",
                            item.get("razao_social") or "",
                            doc_masc,
                            item.get("vendedor_external_id") or item.get("vendedor_id") or "",
                            item.get("status") or "",
                            item.get("motivo_codigo") or "",
                            atualizado,
                            deletado_txt,
                            resumo,
                        ),
                    )
                elif tabela == "notas_fiscais_erp":
                    self.con.execute(
                        """INSERT INTO notas_fiscais_erp
                           (id, pedido_id, numero, serie, chave, status, ambiente,
                            conta_como_real, valor_total_cents, emitida_em, atualizado_em, resumo_json)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                           ON CONFLICT(id) DO UPDATE SET
                            pedido_id=excluded.pedido_id, numero=excluded.numero, serie=excluded.serie,
                            chave=excluded.chave, status=excluded.status, ambiente=excluded.ambiente,
                            conta_como_real=excluded.conta_como_real, valor_total_cents=excluded.valor_total_cents,
                            emitida_em=excluded.emitida_em, atualizado_em=excluded.atualizado_em, resumo_json=excluded.resumo_json""",
                        (
                            item_id,
                            item.get("pedido_id") or "",
                            str(item.get("numero") or ""),
                            str(item.get("serie") or ""),
                            item.get("chave") or "",
                            item.get("status") or "",
                            item.get("ambiente") or "",
                            _int_ou_none(item.get("conta_como_real")),
                            _int_ou_none(item.get("valor_total_cents") if item.get("valor_total_cents") is not None else item.get("total_cents")),
                            item.get("emitida_em") or "",
                            atualizado,
                            resumo,
                        ),
                    )
                elif tabela == "titulos_erp":
                    valor_c = item.get("valor_cents") if item.get("valor_cents") is not None else item.get("valor_centavos")
                    saldo_c = item.get("saldo_cents") if item.get("saldo_cents") is not None else item.get("saldo_centavos")
                    self.con.execute(
                        """INSERT INTO titulos_erp
                           (id, external_id, nota_id, parcela, total_parcelas, vencimento,
                            valor_cents, saldo_cents, status, ambiente, conta_como_real,
                            atualizado_em, deletado_em, resumo_json)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                           ON CONFLICT(id) DO UPDATE SET
                            external_id=excluded.external_id, nota_id=excluded.nota_id,
                            parcela=excluded.parcela, total_parcelas=excluded.total_parcelas,
                            vencimento=excluded.vencimento, valor_cents=excluded.valor_cents,
                            saldo_cents=excluded.saldo_cents, status=excluded.status,
                            ambiente=excluded.ambiente, conta_como_real=excluded.conta_como_real,
                            atualizado_em=excluded.atualizado_em, deletado_em=excluded.deletado_em,
                            resumo_json=excluded.resumo_json""",
                        (
                            item_id,
                            item.get("external_id") or "",
                            item.get("nota_id") or "",
                            _int_ou_none(item.get("parcela")),
                            _int_ou_none(item.get("total_parcelas")),
                            str(item.get("vencimento") or ""),
                            _int_ou_none(valor_c),
                            _int_ou_none(saldo_c),
                            item.get("status") or "",
                            item.get("ambiente") or "",
                            _int_ou_none(item.get("conta_como_real")),
                            atualizado,
                            deletado_txt,
                            resumo,
                        ),
                    )
        return cont

    def listar_recebidos(self, tabela: str, filtro: str = "", limite: int = 500) -> list[dict]:
        self._validar_tabela_recebidos(tabela)
        cols = k.COLUNAS_RETORNO[tabela]
        if filtro:
            cond = " OR ".join(f"CAST({_q(c)} AS TEXT) LIKE ?" for c in cols)
            rs = self.con.execute(
                f"SELECT * FROM {tabela} WHERE {cond} ORDER BY atualizado_em DESC, id DESC LIMIT ?",
                [f"%{filtro}%"] * len(cols) + [limite],
            )
        else:
            rs = self.con.execute(f"SELECT * FROM {tabela} ORDER BY atualizado_em DESC, id DESC LIMIT ?", (limite,))
        return [dict(r) for r in rs]

    def contar_recebidos(self, tabela: str) -> int:
        self._validar_tabela_recebidos(tabela)
        return self.con.execute(f"SELECT count(*) FROM {tabela}").fetchone()[0]

    def ler_cursor_recebimento(self, destino: str, recurso: str) -> dict | None:
        linha = self.con.execute(
            "SELECT destino, recurso, watermark, ultimo_cursor, atualizado_em, total_recebidos FROM cursores_recebimento WHERE destino=? AND recurso=?",
            (destino, recurso),
        ).fetchone()
        return dict(linha) if linha else None

    def salvar_cursor_recebimento(
        self,
        destino: str,
        recurso: str,
        watermark: str | None,
        ultimo_cursor: str | None = None,
        total_recebidos: int = 0,
    ) -> None:
        with self.con:
            self.con.execute(
                """INSERT INTO cursores_recebimento (destino, recurso, watermark, ultimo_cursor, atualizado_em, total_recebidos)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(destino, recurso) DO UPDATE SET
                    watermark=excluded.watermark, ultimo_cursor=excluded.ultimo_cursor,
                    atualizado_em=excluded.atualizado_em, total_recebidos=cursores_recebimento.total_recebidos + excluded.total_recebidos""",
                (destino, recurso, watermark, ultimo_cursor, k.agora_utc(), int(total_recebidos)),
            )

    # ------------------------------------------------------------------------------------------------- sincronização
    def ler_envio(self, destino: str, cad: str) -> EnvioLote | None:
        linha = self.con.execute("SELECT chave, impressao, corpo, lote_id, recusado FROM envios_lotes WHERE destino=? AND cadastro=?",
                                 (destino, cad)).fetchone()
        if linha is None:
            return None
        corpo = json.loads(linha["corpo"]) if linha["corpo"] is not None else None
        return EnvioLote(linha["chave"], linha["impressao"], corpo, linha["lote_id"], bool(linha["recusado"]))

    def preparar_envio(self, destino: str, cad: str, envio: EnvioLote, anterior: EnvioLote | None) -> bool:
        with self.con:
            res = self.con.execute("""INSERT INTO envios_lotes (destino, cadastro, chave, impressao, corpo)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (destino, cadastro) DO UPDATE SET chave=excluded.chave, impressao=excluded.impressao,
                corpo=excluded.corpo, lote_id=NULL, recusado=0
                WHERE envios_lotes.corpo IS NULL AND envios_lotes.chave=?""",
                (destino, cad, envio.chave, envio.impressao, json.dumps(envio.corpo, ensure_ascii=False),
                 anterior.chave if anterior else None))
            return res.rowcount == 1

    def confirmar_envio(self, destino: str, cad: str, chave: str, lote_id: str) -> None:
        with self.con:
            self.con.execute("UPDATE envios_lotes SET lote_id=? WHERE destino=? AND cadastro=? AND chave=? AND corpo IS NOT NULL",
                             (lote_id, destino, cad, chave))

    def encerrar_envio(self, destino: str, cad: str, envio: EnvioLote, recusado: bool, resultado: dict | None = None) -> None:
        with self.con:
            res = self.con.execute("UPDATE envios_lotes SET corpo=NULL, recusado=? WHERE destino=? AND cadastro=? AND chave=? AND corpo IS NOT NULL",
                                   (recusado, destino, cad, envio.chave))
            if res.rowcount and resultado is not None:
                self._inserir_lote(cad, resultado)

    # ------------------------------------------------------------------------------------------------- histórico
    def registrar_lote(self, cad: str, resultado: dict) -> None:
        with self.con:
            self._inserir_lote(cad, resultado)

    def registrar_operacao_rest(
        self,
        cadastro: str,
        operacao: str,
        recurso_rest: str,
        status: str,
        http_status: int | None = None,
        lote_id: str | None = None,
        recebidas: int = 0,
        novas: int = 0,
        atualizadas: int = 0,
        com_erro: int = 0,
        detalhe: str = "",
        erros: list[dict] | None = None,
    ) -> None:
        """Registra uma operação REST unitária, de lote ou de recebimento no histórico local."""
        with self.con:
            self.con.execute(
                """INSERT INTO historico
                   (em, cadastro, lote_id, status, recebidas, novas, atualizadas, inalteradas, obsoletas, com_erro, detalhe, operacao, recurso_rest, http_status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    k.agora_utc(), cadastro, lote_id or "", status, recebidas, novas, atualizadas,
                    0, 0, com_erro, detalhe, operacao, recurso_rest, http_status,
                ),
            )
            for e in erros or []:
                self.con.execute(
                    "INSERT INTO erros_linha VALUES (?,?,?,?,?,?)",
                    (lote_id or "", cadastro, e.get("external_id"), e.get("campo"), e.get("codigo"), e.get("mensagem")),
                )

    def _inserir_lote(self, cad: str, resultado: dict) -> None:
        c = resultado.get("contagens") or {}
        operacao = resultado.get("operacao") or "lote"
        recurso_rest = resultado.get("recurso_rest") or ""
        http_status = resultado.get("http_status")
        self.con.execute(
            """INSERT INTO historico
               (em, cadastro, lote_id, status, recebidas, novas, atualizadas, inalteradas, obsoletas, com_erro, detalhe, operacao, recurso_rest, http_status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                k.agora_utc(), cad, resultado.get("lote_id"), resultado.get("status"), c.get("recebidas"), c.get("novas"), c.get("atualizadas"),
                c.get("inalteradas"), c.get("obsoletas"), c.get("com_erro"), resultado.get("detalhe", ""),
                operacao, recurso_rest, http_status,
            ),
        )
        for e in resultado.get("erros") or []:
            self.con.execute("INSERT INTO erros_linha VALUES (?,?,?,?,?,?)", (resultado.get("lote_id"), cad, e.get("external_id"), e.get("campo"), e.get("codigo"), e.get("mensagem")))

    def historico(
        self,
        limite: int = 200,
        operacao: str | None = None,
        filtro: str = "",
        data_de: date | str | None = None,
        data_ate: date | str | None = None,
        tz: tzinfo | None = None,
    ) -> list[dict]:
        de_dt = parsear_data_filtro(data_de) if isinstance(data_de, str) else data_de
        ate_dt = parsear_data_filtro(data_ate) if isinstance(data_ate, str) else data_ate
        if de_dt and ate_dt and de_dt > ate_dt:
            return []

        clausulas: list[str] = []
        params: list[object] = []
        if operacao and operacao != "todas":
            if operacao == "lote":
                clausulas.append("(operacao IS NULL OR operacao IN ('lote', 'lote_completo', 'lote_legado'))")
            elif operacao == "unitario":
                clausulas.append("operacao LIKE 'unitario_%'")
            elif operacao == "recebimento":
                clausulas.append("operacao = 'recebimento_get'")
            elif operacao == "simulacao":
                clausulas.append("operacao LIKE 'simulacao_%'")
            else:
                clausulas.append("operacao = ?")
                params.append(operacao)
        if filtro:
            like = f"%{filtro}%"
            clausulas.append("(cadastro LIKE ? OR lote_id LIKE ? OR status LIKE ? OR recurso_rest LIKE ? OR detalhe LIKE ?)")
            params.extend([like, like, like, like, like])
        if de_dt:
            clausulas.append("em >= ?")
            params.append((de_dt - timedelta(days=1)).isoformat())
        if ate_dt:
            clausulas.append("em < ?")
            params.append((ate_dt + timedelta(days=2)).isoformat())

        where = (" WHERE " + " AND ".join(clausulas)) if clausulas else ""
        if de_dt or ate_dt:
            rows = self.con.execute(f"SELECT * FROM historico{where} ORDER BY em DESC, rowid DESC", params)
            filtrados: list[dict] = []
            for r in rows:
                item = dict(r)
                dt_local = data_local_carimbo(str(item.get("em") or ""), tz=tz)
                if dt_local is None:
                    continue
                if de_dt and dt_local < de_dt:
                    continue
                if ate_dt and dt_local > ate_dt:
                    continue
                filtrados.append(item)
                if len(filtrados) >= limite:
                    break
            return filtrados

        params.append(limite)
        return [dict(r) for r in self.con.execute(f"SELECT * FROM historico{where} ORDER BY em DESC, rowid DESC LIMIT ?", params)]

    def erros(self, lote_id: str) -> list[dict]:
        return [dict(r) for r in self.con.execute("SELECT * FROM erros_linha WHERE lote_id=?", (lote_id,))]


# --------------------------------------------------------------------------------------------- filtro e exportação TXT
_RE_CHAVE_API = re.compile(r"\b(mk_(?:live|test)_)[A-Za-z0-9_\-]{4,}\b")
_RE_BEARER = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._\-+/=]{8,}")
_RE_HEADER_SEGREDO = re.compile(r"(?i)\b((?:Authorization|X-Macuxi-Confirmar-Inativacao)\s*:\s*)[^\s,;]+")


def parsear_data_filtro(texto: str | None) -> date | None:
    """Converte data de filtro no formato brasileiro `DD/MM/AAAA` (vazio → `None`)."""
    txt = (texto or "").strip()
    if not txt:
        return None
    try:
        return datetime.strptime(txt, "%d/%m/%Y").date()
    except ValueError as exc:
        raise ValueError(f"Data inválida '{txt}'. Use o formato DD/MM/AAAA (ex.: 05/12/2026).") from exc


def data_local_carimbo(carimbo: str, tz: tzinfo | None = None) -> date | None:
    """Retorna a data civil local (mesmo fuso da coluna 'Data e hora') de um carimbo ISO UTC."""
    txt = (carimbo or "").strip()
    if not txt:
        return None
    try:
        dt = datetime.fromisoformat(txt.replace("Z", "+00:00"))
        dt_local = dt.astimezone(tz) if tz is not None else dt.astimezone()
        return dt_local.date()
    except ValueError:
        return None


def _data_hora_formatada(carimbo: str, tz: tzinfo | None = None) -> str:
    txt = (carimbo or "").strip()
    if not txt:
        return ""
    if tz is None:
        return k.data_hora_local(txt)
    try:
        return datetime.fromisoformat(txt.replace("Z", "+00:00")).astimezone(tz).strftime("%d/%m/%Y %H:%M:%S")
    except ValueError:
        return txt


def _sanitizar_texto_exportacao(texto: object, chaves_sensiveis: Iterable[str] = ()) -> str:
    """Remove ou mascara qualquer segredo/chave de API antes de gravar o TXT do histórico (Regra 1)."""
    s = "" if texto is None else str(texto)
    for segredo in chaves_sensiveis:
        seg = (segredo or "").strip()
        if len(seg) >= 6:
            s = s.replace(seg, "[OCULTO]")
    s = _RE_CHAVE_API.sub(r"\1••••••••", s)
    s = _RE_BEARER.sub(r"\1[OCULTO]", s)
    s = _RE_HEADER_SEGREDO.sub(r"\1[OCULTO]", s)
    return s


def _registro_tem_erro(item: dict) -> bool:
    status = str(item.get("status") or "")
    if status.startswith("pre_condicao"):
        return False
    com_erro = item.get("com_erro") or 0
    http_st = item.get("http_status")
    return bool(com_erro) or (http_st is not None and int(http_st) >= 400)


def formatar_historico_txt(
    itens: list[dict],
    *,
    versao_simulador: str,
    filtro_operacao: str = "Todas",
    filtro_data_de: str = "",
    filtro_data_ate: str = "",
    filtro_busca: str = "",
    obter_erros_linha: Callable[[str], list[dict]] | None = None,
    gerado_em: str | None = None,
    rotulos_operacao: dict[str, str] | None = None,
    rotulos_cadastro: dict[str, str] | None = None,
    chaves_sensiveis: Iterable[str] = (),
    tz: tzinfo | None = None,
) -> str:
    """Formata em texto puro (UTF-8) os registros filtrados do Histórico sem incluir chave de API ou segredos."""
    agora_txt = gerado_em or (
        datetime.now(tz).strftime("%d/%m/%Y %H:%M:%S") if tz is not None else datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    )
    total = len(itens)
    total_erros = sum(1 for item in itens if _registro_tem_erro(item))
    rot_op = rotulos_operacao or {}
    rot_cad = rotulos_cadastro or {**k.ROTULOS_RECURSOS_REST, **k.ROTULOS_TABELAS_RETORNO, **k.ROTULOS}
    segredos = tuple(chaves_sensiveis)

    de_txt = (filtro_data_de or "").strip() or "(sem limite)"
    ate_txt = (filtro_data_ate or "").strip() or "(sem limite)"
    busca_txt = _sanitizar_texto_exportacao((filtro_busca or "").strip(), segredos) or "(vazio)"

    linhas: list[str] = [
        "================================================================================",
        "Macuxi ERP · Simulador do banco do cliente — Exportação do Histórico",
        "================================================================================",
        f"Versão do simulador : {versao_simulador}",
        f"Gerado em           : {agora_txt}",
        f"Filtro operação     : {filtro_operacao}",
        f"Filtro data         : De {de_txt} até {ate_txt}",
        f"Filtro busca        : {busca_txt}",
        f"Total de registros  : {total}",
        f"Total com erro      : {total_erros}",
        "================================================================================",
    ]

    if not itens:
        linhas.append("")
        linhas.append("Nenhum registro encontrado para os filtros aplicados.")
        return "\n".join(linhas) + "\n"

    for idx, item in enumerate(itens, start=1):
        op_cod = str(item.get("operacao") or "lote")
        op_rot = rot_op.get(op_cod, op_cod)
        cad_key = str(item.get("cadastro") or "")
        cad_rot = rot_cad.get(cad_key, cad_key)
        data_hora = _data_hora_formatada(str(item.get("em") or ""), tz=tz)
        recurso_rest = _sanitizar_texto_exportacao(item.get("recurso_rest") or "-", segredos)
        lote_id = _sanitizar_texto_exportacao(item.get("lote_id") or "-", segredos)
        http_st = "-" if item.get("http_status") is None else str(item.get("http_status"))
        status = _sanitizar_texto_exportacao(item.get("status") or "-", segredos)
        qtd = "-" if item.get("recebidas") is None else str(item.get("recebidas"))
        novas = "-" if item.get("novas") is None else str(item.get("novas"))
        atualiz = "-" if item.get("atualizadas") is None else str(item.get("atualizadas"))
        erros_n = "-" if item.get("com_erro") is None else str(item.get("com_erro"))
        detalhe = _sanitizar_texto_exportacao(item.get("detalhe") or "", segredos)

        linhas.append("")
        linhas.append(f"[{idx}/{total}] {data_hora} | {op_rot} | {cad_rot}")
        linhas.append(f"  Endpoint REST : {recurso_rest}")
        linhas.append(f"  Lote / ID     : {lote_id}")
        linhas.append(f"  HTTP / Situação: {http_st} | {status}")
        linhas.append(f"  Contagens     : Qtd={qtd} | Novas={novas} | Atualiz.={atualiz} | Erros={erros_n}")
        if detalhe:
            linhas.append(f"  Detalhes      : {detalhe}")

        lote_bruto = str(item.get("lote_id") or "")
        if obter_erros_linha and lote_bruto:
            erros_linha = obter_erros_linha(lote_bruto)
            if erros_linha:
                linhas.append(f"  Erros por linha ({len(erros_linha)}):")
                for err in erros_linha:
                    ext = _sanitizar_texto_exportacao(err.get("external_id") or "-", segredos)
                    campo = _sanitizar_texto_exportacao(err.get("campo") or "-", segredos)
                    cod = _sanitizar_texto_exportacao(err.get("codigo") or "-", segredos)
                    msg = _sanitizar_texto_exportacao(err.get("mensagem") or "-", segredos)
                    linhas.append(f"    - {ext} | {campo} | {cod} | {msg}")

    return "\n".join(linhas) + "\n"


def validar_pasta_csv(pasta: Path | str) -> dict:
    """Confere todos os 8 CSVs obrigatórios de uma pasta antes da importação/integração."""
    raiz = Path(pasta)
    arquivos_res: list[dict] = []
    presentes = 0
    total_linhas = 0
    total_validas = 0
    total_erros = 0
    tem_pendencia = False

    for cad in k.ORDEM:
        nome_arq = f"{cad}.csv"
        arq = raiz / nome_arq
        if not arq.exists():
            tem_pendencia = True
            arquivos_res.append({
                "cadastro": cad,
                "rotulo": k.ROTULOS[cad],
                "arquivo": nome_arq,
                "existe": False,
                "status": "ausente",
                "linhas": 0,
                "validas": 0,
                "erros": 0,
                "detalhe": "Arquivo não encontrado na pasta",
            })
            continue

        presentes += 1
        try:
            texto = arq.read_text(encoding="utf-8-sig")
            primeira = texto.split("\n", 1)[0]
            sep = ";" if primeira.count(";") >= primeira.count(",") else ","
            leitor = csv.DictReader(io.StringIO(texto), delimiter=sep)
            cab = {c.strip() for c in (leitor.fieldnames or ()) if c}
            if "external_id" not in cab:
                tem_pendencia = True
                arquivos_res.append({
                    "cadastro": cad,
                    "rotulo": k.ROTULOS[cad],
                    "arquivo": nome_arq,
                    "existe": True,
                    "status": "erro",
                    "linhas": 0,
                    "validas": 0,
                    "erros": 1,
                    "detalhe": "Cabeçalho inválido (falta coluna external_id)",
                })
                total_erros += 1
                continue

            linhas_n = 0
            validas_n = 0
            erros_n = 0
            motivos: dict[str, int] = {}
            for bruta in leitor:
                linha = {(a or "").strip(): ("" if b is None else str(b)).strip() for a, b in bruta.items() if a}
                if not any(linha.values()):
                    continue
                linhas_n += 1
                _, errs = k.para_registro(cad, linha)
                if errs:
                    erros_n += 1
                    chave_m = errs[0]
                    motivos[chave_m] = motivos.get(chave_m, 0) + 1
                else:
                    validas_n += 1

            total_linhas += linhas_n
            total_validas += validas_n
            total_erros += erros_n
            if linhas_n == 0:
                tem_pendencia = True
                arquivos_res.append({
                    "cadastro": cad,
                    "rotulo": k.ROTULOS[cad],
                    "arquivo": nome_arq,
                    "existe": True,
                    "status": "erro",
                    "linhas": 0,
                    "validas": 0,
                    "erros": 0,
                    "detalhe": "Arquivo sem linhas de dados",
                })
            elif erros_n > 0:
                tem_pendencia = True
                top = sorted(motivos.items(), key=lambda x: -x[1])[:2]
                resumo_m = "; ".join(f"{n} × {m}" for m, n in top)
                arquivos_res.append({
                    "cadastro": cad,
                    "rotulo": k.ROTULOS[cad],
                    "arquivo": nome_arq,
                    "existe": True,
                    "status": "erro",
                    "linhas": linhas_n,
                    "validas": validas_n,
                    "erros": erros_n,
                    "detalhe": resumo_m,
                })
            else:
                arquivos_res.append({
                    "cadastro": cad,
                    "rotulo": k.ROTULOS[cad],
                    "arquivo": nome_arq,
                    "existe": True,
                    "status": "ok",
                    "linhas": linhas_n,
                    "validas": validas_n,
                    "erros": 0,
                    "detalhe": f"{validas_n:,}".replace(",", ".") + " linha(s) válida(s)",
                })
        except OSError as exc:
            tem_pendencia = True
            total_erros += 1
            arquivos_res.append({
                "cadastro": cad,
                "rotulo": k.ROTULOS[cad],
                "arquivo": nome_arq,
                "existe": True,
                "status": "erro",
                "linhas": 0,
                "validas": 0,
                "erros": 1,
                "detalhe": f"Erro ao ler arquivo: {exc}",
            })

    return {
        "pasta": str(raiz),
        "ok": (not tem_pendencia) and presentes == len(k.ORDEM) and total_erros == 0,
        "presentes": presentes,
        "total_arquivos": len(k.ORDEM),
        "total_linhas": total_linhas,
        "total_validas": total_validas,
        "total_erros": total_erros,
        "arquivos": arquivos_res,
    }
