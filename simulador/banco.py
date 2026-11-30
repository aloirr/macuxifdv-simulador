"""Banco simulado do cliente: SQLite num arquivo só, uma tabela por cadastro, com as colunas do CSV.

- Importar a pasta `mockup-data/`: cada `<cadastro>.csv` entra na tabela do mesmo nome. Linha nova ou alterada ganha
  `alterado_em` de agora (é o que faz ela entrar no próximo delta); linha igual não muda.
- O delta para o ERP é tudo com (`alterado_em`, `external_id`) depois do cursor que o próprio ERP devolveu.
"""
from __future__ import annotations

import csv
import io
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from . import contrato as k


# Colunas que bases e CSV antigos podem não ter: entram por ALTER TABLE, e o CSV sem o cabeçalho delas não apaga o que já está gravado.
CAMPOS_OPCIONAIS = {
    "filial": ["regime_pis_cofins"],
    "produto": ["cest", "catalogo_no_external_id", "categoria", "marca_codigo", "aplicacao", "oferece_junto",
                *[f"referencia_{i}" for i in range(1, k.MAX_REFERENCIAS + 1)], *[f"marca_referencia_{i}" for i in range(1, k.MAX_REFERENCIAS + 1)]],
}


def _q(nome: str) -> str:
    return '"' + nome.replace('"', '""') + '"'


@dataclass(frozen=True)
class EnvioLote:
    chave: str
    impressao: str
    corpo: dict | None
    lote_id: str | None = None
    recusado: bool = False


class Banco:
    def __init__(self, caminho: str | Path):
        self.caminho = str(caminho)
        self.con = sqlite3.connect(self.caminho, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self._criar()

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
            self.con.execute("CREATE TABLE IF NOT EXISTS historico (em TEXT, cadastro TEXT, lote_id TEXT, status TEXT, recebidas INT, novas INT,"
                             " atualizadas INT, inalteradas INT, obsoletas INT, com_erro INT, detalhe TEXT)")
            self.con.execute("CREATE TABLE IF NOT EXISTS erros_linha (lote_id TEXT, cadastro TEXT, external_id TEXT, campo TEXT, codigo TEXT, mensagem TEXT)")
            self.con.execute("""CREATE TABLE IF NOT EXISTS envios_lotes (
                destino TEXT NOT NULL, cadastro TEXT NOT NULL, chave TEXT NOT NULL, impressao TEXT NOT NULL,
                corpo TEXT, lote_id TEXT, recusado INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (destino, cadastro)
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

    # ------------------------------------------------------------------------------------------------- CSV
    def importar_csv(self, cad: str, arquivo: Path) -> dict:
        """Upsert do CSV: devolve contagens (novas, alteradas, iguais, ignoradas)."""
        texto = arquivo.read_text(encoding="utf-8-sig")
        sep = ";" if texto.split("\n", 1)[0].count(";") >= texto.split("\n", 1)[0].count(",") else ","
        leitor = csv.DictReader(io.StringIO(texto), delimiter=sep)
        cols = k.colunas(cad)
        # Sem o cabeçalho de um campo opcional, o upsert mantém o que já está gravado.
        cabecalho = {c.strip() for c in leitor.fieldnames or ()}
        cols = [c for c in cols if c not in CAMPOS_OPCIONAIS.get(cad, []) or c in cabecalho]
        c = {"novas": 0, "alteradas": 0, "iguais": 0, "ignoradas": 0}
        atuais = {r["external_id"]: dict(r) for r in self.con.execute(f"SELECT * FROM {cad}")}
        agora = k.agora_utc()
        lote = []
        for linha in leitor:
            linha = {(a or "").strip(): (b or "").strip() for a, b in linha.items() if a}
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
            c["alteradas" if velho else "novas"] += 1
            # linha nova mantém o alterado_em do CSV (se vier); linha alterada passa a valer agora
            if velho or not novo["alterado_em"]:
                novo["alterado_em"] = agora
            lote.append([novo[col] for col in cols])
        marcas = ", ".join("?" for _ in cols)
        upd = ", ".join(f"{_q(x)}=excluded.{_q(x)}" for x in cols if x != "external_id")
        self.con.executemany(f"INSERT INTO {cad} ({', '.join(map(_q, cols))}) VALUES ({marcas}) ON CONFLICT(external_id) DO UPDATE SET {upd}", lote)
        self.con.commit()
        return c

    def importar_pasta(self, pasta: Path) -> dict[str, dict]:
        res = {}
        for cad in k.ORDEM:
            arq = Path(pasta) / f"{cad}.csv"
            if arq.exists():
                res[cad] = self.importar_csv(cad, arq)
        return res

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

    def _inserir_lote(self, cad: str, resultado: dict) -> None:
        c = resultado.get("contagens") or {}
        self.con.execute("INSERT INTO historico VALUES (?,?,?,?,?,?,?,?,?,?,?)", (
            k.agora_utc(), cad, resultado.get("lote_id"), resultado.get("status"), c.get("recebidas"), c.get("novas"), c.get("atualizadas"),
            c.get("inalteradas"), c.get("obsoletas"), c.get("com_erro"), resultado.get("detalhe", "")))
        for e in resultado.get("erros") or []:
            self.con.execute("INSERT INTO erros_linha VALUES (?,?,?,?,?,?)", (resultado.get("lote_id"), cad, e.get("external_id"), e.get("campo"), e.get("codigo"), e.get("mensagem")))

    def historico(self, limite: int = 200) -> list[dict]:
        return [dict(r) for r in self.con.execute("SELECT * FROM historico ORDER BY em DESC LIMIT ?", (limite,))]

    def erros(self, lote_id: str) -> list[dict]:
        return [dict(r) for r in self.con.execute("SELECT * FROM erros_linha WHERE lote_id=?", (lote_id,))]
