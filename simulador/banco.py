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
from .saldos import depois_do_cursor, identificador, marco, par_estoque, recusas


_ID_ANTIGO = re.compile(r"^(THA|BAP)-(FIL|VEN|FOR|PRZ|PRO|PRE|TAB|EST|DEP|CLI|USR)-")


# Colunas que bases e CSV antigos podem não ter: entram por ALTER TABLE, e o CSV sem o cabeçalho delas não apaga o que já está gravado.
CAMPOS_OPCIONAIS = {
    "filial": ["regime_pis_cofins", "minimo_cif_cents", "minimo_faturamento_cents", "modalidade_frete_padrao"],
    "prazo_pagamento": ["valor_minimo_cents"],
    "produto": ["caixa_master_unidade", "caixa_master_quantidade", "caixa_master_ean",
                "cest", "arvore_catalogo", "categoria", "marca_codigo", "aplicacao", "oferece_junto",
                "desconto_maximo_pct", "etiquetas", "similares", "referencias_adicionais",
                *[f"referencia_{i}" for i in range(1, k.NUM_REFERENCIAS_FIXAS + 1)], *[f"marca_referencia_{i}" for i in range(1, k.NUM_REFERENCIAS_FIXAS + 1)]],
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
    _BASE_ATUAL = "simulacao.sqlite3"

    @classmethod
    def abrir_perfil(
        cls, pasta: Path, perfil: str, destino_legado: str | None = None, rascunho: Path | None = None,
    ) -> Banco:
        pasta_perfil = pasta / "perfis" / perfil
        pasta_perfil.mkdir(parents=True, exist_ok=True)
        atual = pasta_perfil / cls._BASE_ATUAL
        if atual.is_file():
            return cls(atual)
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
                        # Não adotar códigos do pacote antigo em um perfil novo.
                        if cls._pacote_anterior(snapshot):
                            continue
                        destinos = set()
                        for tabela in ("cursores_recebimento", "envios_lotes", "saldo_vinculo", "pendencias_envio"):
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
            if "limite_local" not in {r["name"] for r in self.con.execute("PRAGMA table_info(envios_lotes)")}:
                self.con.execute("ALTER TABLE envios_lotes ADD COLUMN limite_local TEXT")
                for v in self.con.execute("SELECT destino, cadastro, corpo FROM envios_lotes WHERE corpo IS NOT NULL"):
                    self._reservar_instantes(v["destino"], v["cadastro"], json.loads(v["corpo"]))
            self.con.execute("""CREATE TABLE IF NOT EXISTS saldo_vinculo (
                destino TEXT NOT NULL, filial TEXT NOT NULL, produto TEXT NOT NULL, external_id TEXT NOT NULL,
                PRIMARY KEY (destino, filial, produto), UNIQUE (destino, external_id)
            )""")
            migrar_pendencias = self.con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pendencias_envio'"
            ).fetchone() is None
            self.con.execute("""CREATE TABLE IF NOT EXISTS pendencias_envio (
                destino TEXT NOT NULL, cadastro TEXT NOT NULL, chave TEXT NOT NULL, alterado_em TEXT NOT NULL,
                PRIMARY KEY (destino, cadastro, chave)
            )""")
            if migrar_pendencias:
                self._recuperar_ultimo_saldo_recusado()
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

    @staticmethod
    def _pacote_anterior(con: sqlite3.Connection) -> bool:
        # Só as assinaturas dos pacotes descontinuados. Preserva SKU natural com hífen.
        produtos = {r[1] for r in con.execute("PRAGMA table_info(produto)")}
        tem_sku = {"sku", "external_id"} <= produtos
        sku_valido = "SELECT external_id FROM produto WHERE external_id = sku"
        for cad in k.ORDEM:
            colunas = {r[1] for r in con.execute(f"PRAGMA table_info({cad})")}
            for campo in colunas.intersection(k.colunas(cad)):
                if campo not in ("external_id", "oferece_junto", "similares") and not campo.endswith("_external_id"):
                    continue
                coluna = _q(campo)
                if campo in ("similares", "oferece_junto"):
                    for linha, in con.execute(
                        f"SELECT {coluna} FROM produto WHERE {coluna} GLOB '*THA-*' OR {coluna} GLOB '*BAP-*'"
                    ):
                        for codigo in linha.split("|"):
                            if (_ID_ANTIGO.match(codigo.strip())
                                    and not (tem_sku and con.execute(sku_valido + " AND sku=?", (codigo.strip(),)).fetchone())):
                                return True
                    continue
                cond = f"({coluna} GLOB 'THA-*' OR {coluna} GLOB 'BAP-*')"
                if tem_sku and (campo == "produto_external_id" or (campo == "external_id" and cad == "produto")):
                    cond += f" AND {coluna} NOT IN ({sku_valido})"
                if any(_ID_ANTIGO.match(c) for c, in con.execute(f"SELECT {coluna} FROM {cad} WHERE {cond}")):
                    return True
        return False

    def simulacao_anterior(self) -> bool:
        return self._pacote_anterior(self.con)

    def exigir_formato_atual(self) -> None:
        if self.simulacao_anterior():
            raise ValueError("Em Empresa, carregue a pasta mockup-data do pacote atual.")

    def primeira_carga(self, destino: str) -> bool:
        """O primeiro envio das oito tabelas também pode ser um delta manual ou automático."""
        return all(self.contar(c) for c in k.ORDEM) and not self.con.execute(
            """SELECT 1 FROM envios_lotes e
               JOIN historico h ON h.lote_id=e.lote_id AND h.cadastro=e.cadastro
               WHERE e.destino=? AND e.cadastro='produto' AND e.corpo IS NULL AND e.recusado=0
                 AND h.status='concluido' AND COALESCE(h.com_erro, 0)=0 LIMIT 1""", (destino,)
        ).fetchone()

    def iniciar_simulacao(self, pasta: Path, conferencia: dict) -> tuple[Banco, dict]:
        """Importação explícita em arquivo novo, sem aproveitar linhas, cursores ou pendências."""
        anterior = Path(self.caminho)
        if not self.simulacao_anterior() or anterior.name != "banco_cliente.sqlite3":
            raise ValueError("Reabra a empresa antes de iniciar a simulação.")
        atual = anterior.with_name(self._BASE_ATUAL)
        with TemporaryDirectory(dir=anterior.parent) as tmp:
            copia = Path(tmp) / atual.name
            with Banco(copia) as nova:
                res = nova.importar_pasta(pasta)
                if (not conferencia.get("ok") or set(res) != set(k.ORDEM)
                        or any(nova.contar(a["cadastro"]) != a["validas"] for a in conferencia["arquivos"])):
                    raise ValueError("Confira os oito arquivos da simulação e os códigos repetidos.")
                for cad, campo in (("filial", "codigo"), ("forma_pagamento", "codigo"), ("produto", "sku")):
                    if nova.con.execute(f"SELECT 1 FROM {cad} WHERE external_id IS NOT {campo} LIMIT 1").fetchone():
                        raise ValueError("Use a pasta mockup-data do pacote atual do simulador.")
                nova.con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            with self.con:
                self.con.execute("BEGIN IMMEDIATE")
                if self.con.execute("SELECT 1 FROM envios_lotes WHERE corpo IS NOT NULL LIMIT 1").fetchone():
                    raise ValueError("Há um envio pendente. Confira o lote antes de abrir outra simulação.")
                try:
                    os.link(copia, atual)
                except FileExistsError:
                    raise ValueError("Outra janela já iniciou a simulação. Reabra a empresa.") from None
        return Banco(atual), res

    def chaves_da_carga(self, cad: str, campo: str) -> dict[str, str]:
        """Só a chave de negócio e o identificador, sem carregar cada ficha em memória."""
        if cad not in k.ORDEM or campo not in k.colunas(cad):
            raise ValueError("Campo de conferência desconhecido.")
        sql = f"SELECT {_q(campo)}, external_id FROM {_q(cad)}"
        chaves: dict[str, str] = {}
        for valor, ext in self.con.execute(sql):
            chave = str(valor or "").strip()
            if cad == "filial":
                chave = re.sub(r"[./\- ]", "", chave)
            if chave and chaves.setdefault(chave, ext) != ext:
                raise ValueError(f"{k.ROTULOS[cad]} com código repetido na base local. Confira os CSV da simulação.")
        return chaves

    def linhas(self, cad: str, filtro: str = "", limite: int = 500) -> list[dict]:
        cols = k.colunas(cad)
        if filtro:
            cond = " OR ".join(f"{_q(c)} LIKE ?" for c in cols)
            rs = self.con.execute(f"SELECT * FROM {cad} WHERE {cond} ORDER BY external_id LIMIT ?", [f"%{filtro}%"] * len(cols) + [limite])
        else:
            rs = self.con.execute(f"SELECT * FROM {cad} ORDER BY external_id LIMIT ?", (limite,))
        return [dict(r) for r in rs]

    def obter(self, cad: str, external_id: str) -> dict | None:
        """Recupera a linha selecionada pela chave exata, sem o limite da busca textual."""
        registro = self.con.execute(f"SELECT * FROM {_q(cad)} WHERE external_id=?", (external_id,)).fetchone()
        return dict(registro) if registro is not None else None

    def _reservar_instantes(self, destino: str, cad: str, corpo: dict) -> None:
        # O reenvio pode usar uma versão mais recente do que a salva no próprio cadastro.
        # Reservá-la dentro da transação evita que uma edição feita em voo fique atrás do cursor.
        cursor = corpo.get("cursor") or {}
        data = max((r["alterado_em"] for r in corpo.get("registros", []) if r.get("alterado_em")), default="")
        data = max(data, cursor.get("alterado_em") or "")
        if data:
            self.con.execute("""UPDATE envios_lotes SET limite_local = ?
                WHERE destino=? AND cadastro=? AND (limite_local IS NULL OR limite_local < ?)""",
                (data, destino, cad, data))

    def _piso_envio(self, cad: str) -> str:
        return self.con.execute("SELECT max(limite_local) FROM envios_lotes WHERE cadastro=?", (cad,)).fetchone()[0] or ""

    def _proximo_instante(self, cad: str) -> str:
        # O cursor também tem precisão de milissegundo. Uma edição do mesmo código
        # (ou de um código menor) no mesmo instante precisa ficar à frente dele.
        ultimo = max(self.con.execute(f"SELECT max(alterado_em) FROM {_q(cad)}").fetchone()[0] or "",
                     self._piso_envio(cad))
        agora = k.agora_utc()
        if ultimo and ultimo >= agora:
            try:
                return max(agora, depois_do_cursor({"alterado_em": ultimo}))
            except (ValueError, OverflowError):
                pass  # Uma data inválida do arquivo pode ser corrigida na ficha.
        return agora

    def _codigos_reservados(self) -> dict[str, tuple[str, str]]:
        reservas = {}
        for r in self.con.execute("SELECT external_id, filial, produto FROM saldo_vinculo"):
            reservas[r["external_id"]] = (r["filial"], r["produto"])
        for r in self.con.execute("SELECT corpo FROM envios_lotes WHERE cadastro='estoque' AND corpo IS NOT NULL"):
            for reg in json.loads(r["corpo"])["registros"]:
                reservas[reg["external_id"]] = par_estoque(reg)
        return reservas

    @staticmethod
    def _validar_deposito(dados: dict, anterior: dict | None, reservas: dict) -> None:
        par = par_estoque(dados)
        antigo = par_estoque(anterior or {})
        if all(antigo) and par != antigo:
            raise ValueError("Para trocar a filial ou o produto, inative o depósito anterior e crie outro com novo código.")
        if reservas.get(dados["external_id"].strip(), par) != par:
            raise ValueError("Este código já identifica outro saldo no ERP. Use um novo código para este depósito.")

    def _dados_gravacao(self, cad: str, linha: dict, tocar: bool) -> dict:
        cols = k.colunas(cad)
        dados = {c: ("" if linha.get(c) is None else str(linha.get(c))) for c in cols}
        if tocar or not dados["alterado_em"]:
            dados["alterado_em"] = self._proximo_instante(cad)
        if not dados["ativo"]:
            dados["ativo"] = "1"
        return dados

    def gravar_manual(self, cad: str, linha: dict, original: dict | None) -> bool:
        """Novo só insere. Editar só atualiza a linha se ainda for a mesma aberta na ficha."""
        with self.con:
            self.con.execute("BEGIN IMMEDIATE")
            return self._gravar_manual(cad, linha, original)

    def _gravar_manual(self, cad: str, linha: dict, original: dict | None) -> bool:
        dados = self._dados_gravacao(cad, linha, tocar=True)
        cols = k.colunas(cad)
        if not dados["external_id"].strip():
            raise ValueError("Informe o identificador externo.")
        if cad == "estoque":
            self._validar_deposito(dados, original, self._codigos_reservados())
        if cad == "produto":
            adicionais = dados["referencias_adicionais"]
            if adicionais != (original or {}).get("referencias_adicionais"):
                k.ler_referencias_adicionais(adicionais)
            # Omissão em arquivo antigo preserva os dados do ERP. Remoção manual é explícita.
            fixas = [f"referencia_{i}" for i in range(1, k.NUM_REFERENCIAS_FIXAS + 1)]
            if original and not adicionais.strip() and not any(dados[c].strip() for c in fixas):
                if original.get("referencias_adicionais") or any(original.get(c) for c in fixas):
                    dados["referencias_adicionais"] = "[]"
        if original is None:
            marcas = ", ".join("?" for _ in cols)
            sql = (f"INSERT INTO {_q(cad)} ({', '.join(map(_q, cols))}) VALUES ({marcas}) "
                   "ON CONFLICT(external_id) DO NOTHING")
            valores = [dados[c] for c in cols]
        else:
            if original["external_id"] != dados["external_id"]:
                raise ValueError("O identificador externo não pode ser alterado.")
            # Comparação e escrita na mesma instrução. IS inclui NULL em bases antigas.
            editaveis = [c for c in cols if c != "external_id"]
            campos = ", ".join(f"{_q(c)}=?" for c in editaveis)
            condicao = " AND ".join(f"{_q(c)} IS ?" for c in cols)
            sql = f"UPDATE {_q(cad)} SET {campos} WHERE {condicao}"
            valores = [dados[c] for c in editaveis] + [original[c] for c in cols]
        return self.con.execute(sql, valores).rowcount == 1

    def gravar(self, cad: str, linha: dict, tocar: bool = True) -> None:
        """Insere ou atualiza uma linha para carga de dados."""
        with self.con:
            self.con.execute("BEGIN IMMEDIATE")
            cols = k.colunas(cad)
            dados = self._dados_gravacao(cad, linha, tocar)
            if cad == "estoque":
                self._validar_deposito(dados, self.obter(cad, dados["external_id"]), self._codigos_reservados())
            self._gravar_lote(cad, cols, [[dados[c] for c in cols]])

    def _gravar_lote(self, cad: str, cols: list[str], lote: list) -> None:
        marcas = ", ".join("?" for _ in cols)
        upd = ", ".join(f"{_q(x)}=excluded.{_q(x)}" for x in cols if x != "external_id")
        self.con.executemany(
            f"INSERT INTO {_q(cad)} ({', '.join(map(_q, cols))}) VALUES ({marcas}) ON CONFLICT(external_id) DO UPDATE SET {upd}",
            lote,
        )

    def inativar(self, cad: str, external_id: str) -> None:
        with self.con:
            self.con.execute("BEGIN IMMEDIATE")
            self.con.execute(f"UPDATE {_q(cad)} SET ativo='0', alterado_em=? WHERE external_id=?",
                             (self._proximo_instante(cad), external_id))

    def excluir(self, cad: str, external_id: str) -> None:
        self.con.execute(f"DELETE FROM {cad} WHERE external_id=?", (external_id,))
        self.con.commit()

    def limpar_cadastros(self) -> None:
        """Zera todos os cadastros locais e os lotes em voo/cursores locais (útil antes de uma recarga completa)."""
        with self.con:
            self._limpar_cadastros()

    def _limpar_cadastros(self) -> None:
        for cad in reversed(k.ORDEM):
            self.con.execute(f"DELETE FROM {cad}")
        self.con.execute("DELETE FROM envios_lotes")
        self.con.execute("DELETE FROM saldo_vinculo")
        self.con.execute("DELETE FROM pendencias_envio")
        self.con.execute("DELETE FROM cursores_recebimento")
    def tem_estado_sincronizacao(self) -> bool:
        """Retorna True se houver lotes em voo, cursores ou retornos de sincronizações anteriores no SQLite."""
        tabelas = (
            "envios_lotes",
            "pendencias_envio",
            "saldo_vinculo",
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
            "pendencias_envio",
            "saldo_vinculo",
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
        with self.con:
            self.con.execute("BEGIN IMMEDIATE")
            return self._importar_linhas(cad, linhas, cabecalho)

    def _importar_linhas(self, cad: str, linhas: Iterable[dict[str, str]], cabecalho: set[str] | None) -> dict:
        cols = k.colunas(cad)
        if cabecalho is not None:
            cols = [c for c in cols if c not in CAMPOS_OPCIONAIS.get(cad, []) or c in cabecalho]
        c = {"novas": 0, "alteradas": 0, "iguais": 0, "ignoradas": 0}
        atuais = {r["external_id"]: dict(r) for r in self.con.execute(f"SELECT * FROM {cad}")}
        agora = self._proximo_instante(cad)
        piso_envio = self._piso_envio(cad)
        reservas = self._codigos_reservados() if cad == "estoque" else {}
        lote = []
        vistos: dict[str, int] = {}
        for bruta in linhas:
            linha = {(a or "").strip(): ("" if b is None else str(b)).strip() for a, b in bruta.items() if a}
            ext = linha.get("external_id", "")
            if not ext:
                c["ignoradas"] += 1
                continue
            if cad == "produto" and "referencias_adicionais" in cols:
                try:
                    k.ler_referencias_adicionais(linha.get("referencias_adicionais", ""))
                except ValueError:
                    c["ignoradas"] += 1
                    continue
            novo = {col: linha.get(col, "") for col in cols}
            if not novo["ativo"]:
                novo["ativo"] = "1"
            velho = atuais.get(ext)
            if cad == "estoque":
                self._validar_deposito(novo, velho, reservas)
                reservas[ext] = par_estoque(novo)
            if velho and ext not in vistos and all((velho.get(col) or "") == novo[col] for col in cols if col != "alterado_em"):
                c["iguais"] += 1
                continue
            if ext in vistos:
                novo["alterado_em"] = agora
                lote[vistos[ext]] = [novo[col] for col in cols]
                continue
            c["alteradas" if velho else "novas"] += 1
            if velho or novo["alterado_em"] <= piso_envio:
                novo["alterado_em"] = agora
            vistos[ext] = len(lote)
            lote.append([novo[col] for col in cols])
        if lote:
            self._gravar_lote(cad, cols, lote)
        return c

    @staticmethod
    def _ler_csv(arquivo: Path) -> tuple[csv.DictReader, set[str]]:
        texto = arquivo.read_text(encoding="utf-8-sig")
        sep = ";" if texto.split("\n", 1)[0].count(";") >= texto.split("\n", 1)[0].count(",") else ","
        leitor = csv.DictReader(io.StringIO(texto), delimiter=sep)
        cabecalho = {c.strip() for c in leitor.fieldnames or ()}
        return leitor, cabecalho

    def importar_csv(self, cad: str, arquivo: Path) -> dict:
        return self.importar_linhas(cad, *self._ler_csv(arquivo))

    def importar_conjunto(
        self, fontes: Iterable, *, zerar_local: bool = False,
        cancelado: Callable[[], bool] | None = None, conferir_formato: bool = False,
    ) -> dict[str, dict]:
        """Não deixa uma base parcial disponível para uma carga completa."""
        res = {}
        with self.con:
            self.con.execute("BEGIN IMMEDIATE")
            if zerar_local:
                self._limpar_cadastros()
            for cad, linhas, cabecalho in fontes:
                res[cad] = self._importar_linhas(cad, linhas, cabecalho)
                if cancelado and cancelado():
                    self.con.rollback()
                    return {}
            if conferir_formato:
                self.exigir_formato_atual()
            if any(c["ignoradas"] for c in res.values()):
                self.con.rollback()
        return res

    def importar_pasta(self, pasta: Path) -> dict[str, dict]:
        arquivos = ((cad, Path(pasta) / f"{cad}.csv") for cad in k.ORDEM)
        return self.importar_conjunto(
            ((cad, *self._ler_csv(arq)) for cad, arq in arquivos if arq.exists()), conferir_formato=True,
        )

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
    def _recuperar_ultimo_saldo_recusado(self) -> None:
        """Uma base anterior pode ter deixado o último lote parcial atrás do cursor.

        Atribui somente o erro cujo lote ainda está vinculado ao destino original.
        O histórico avulso não identifica empresa ou conector com segurança.
        """
        for r in self.con.execute("""
            SELECT DISTINCT v.destino, e.filial_external_id, e.produto_external_id, e.alterado_em
            FROM envios_lotes v JOIN erros_linha erro ON erro.lote_id = v.lote_id AND erro.cadastro = v.cadastro
            JOIN estoque e ON e.external_id = erro.external_id
            WHERE v.cadastro = 'estoque' AND v.corpo IS NULL AND erro.campo = 'external_id'
              AND erro.codigo = 'regra_invalida' AND EXISTS (
                SELECT 1 FROM historico h WHERE h.cadastro = 'estoque' AND h.lote_id = v.lote_id
                  AND h.status = 'concluido_com_erros')
        """):
            self.con.execute("INSERT OR IGNORE INTO pendencias_envio VALUES (?, 'estoque', ?, ?)",
                             (r["destino"], identificador("estoque", dict(r)), r["alterado_em"] or k.agora_utc()))

    def vinculos_estoque(self, destino: str) -> dict[tuple[str, str], str]:
        return {(r["filial"], r["produto"]): r["external_id"] for r in self.con.execute(
            "SELECT filial, produto, external_id FROM saldo_vinculo WHERE destino=?", (destino,))}

    def confirmar_saldos(self, destino: str, confirmados: dict[tuple[str, str], str]) -> None:
        if confirmados:
            with self.con:
                self._vincular_saldos(destino, confirmados)

    def _vincular_saldos(self, destino: str, confirmados: dict[tuple[str, str], str]) -> None:
        self.con.executemany("INSERT OR IGNORE INTO saldo_vinculo VALUES (?, ?, ?, ?)",
                             ((destino, *par, ext) for par, ext in confirmados.items()))
        vinculados = self.vinculos_estoque(destino)
        if any(vinculados.get(par) != ext for par, ext in confirmados.items()):
            raise ValueError("O vínculo do saldo mudou. Confira a filial e o produto antes de enviar.")

    def _pendencias(self, destino: str, cad: str) -> dict[str, str]:
        return {r["chave"]: r["alterado_em"] for r in self.con.execute(
            "SELECT chave, alterado_em FROM pendencias_envio WHERE destino=? AND cadastro=?", (destino, cad))}

    @staticmethod
    def _incluir_pendente(reg: dict, pendente: str, cursor: dict | None) -> None:
        # Uma edição nova conserva a posição natural na fila. Só o registro que
        # já ficou atrás do cursor necessita de outra versão para o reenvio.
        if cursor and marco(reg) <= marco(cursor):
            reg["alterado_em"] = max(pendente, depois_do_cursor(cursor))

    def delta(self, cad: str, cursor: dict | None, limite: int = k.LIMITE_REGISTROS_LOTE,
              *, destino: str = "", ja_recusadas: set[str] | None = None) -> list[dict]:
        if not cursor:
            return [dict(r) for r in self.con.execute(
                f"SELECT * FROM {_q(cad)} ORDER BY alterado_em, external_id LIMIT ?", (limite,))]
        rs = self.con.execute(f"""SELECT * FROM {_q(cad)} WHERE (alterado_em, external_id) > (?, ?)
                                  ORDER BY alterado_em, external_id LIMIT ?""", (*marco(cursor), limite))
        linhas = {r["external_id"]: dict(r) for r in rs}
        if destino:
            for ext, instante in self._pendencias(destino, cad).items():
                if ext in linhas or (ja_recusadas and ext in ja_recusadas):
                    continue
                linha = self.obter(cad, ext)
                if linha is not None and marco(linha) <= marco(cursor):
                    self._incluir_pendente(linha, instante, cursor)
                    linhas[ext] = linha
        return sorted(linhas.values(), key=marco)[:limite]

    def pendentes(self, cad: str, cursor: dict | None, *, destino: str = "") -> int:
        if cad == "estoque" and destino:
            return len(self.grupos_estoque(cursor, destino=destino))
        if not cursor:
            return self.contar(cad)
        return self.con.execute(f"""SELECT count(*) FROM {_q(cad)} t WHERE (t.alterado_em, t.external_id) > (?, ?)
            OR EXISTS (SELECT 1 FROM pendencias_envio p WHERE p.destino=? AND p.cadastro=? AND p.chave=t.external_id)""",
            (*marco(cursor), destino, cad)).fetchone()[0]

    def grupo_do_deposito(self, external_id: str) -> list[dict]:
        """Mesma foto da carga para uma única chave de filial e produto."""
        return [dict(linha) for linha in self.con.execute(
            """SELECT e.* FROM estoque e JOIN estoque alvo ON alvo.external_id = ?
                 AND trim(e.filial_external_id) = trim(alvo.filial_external_id)
                 AND trim(e.produto_external_id) = trim(alvo.produto_external_id)
               ORDER BY e.alterado_em, e.external_id""", (external_id,)
        )]

    def depositos_por_saldo(self) -> list[list[dict]]:
        grupos: dict[tuple[str, str], list[dict]] = {}
        for linha in self.con.execute("SELECT * FROM estoque ORDER BY alterado_em, external_id"):
            reg = dict(linha)
            grupos.setdefault(par_estoque(reg), []).append(reg)
        return list(grupos.values())

    def grupos_estoque(self, cursor: dict | None, *, destino: str = "",
                       grupos: list[list[dict]] | None = None,
                       vinculos: dict[tuple[str, str], str] | None = None,
                       incluir_pendencias: bool = True,
                       ja_recusadas: set[str] | None = None) -> list[list[dict]]:
        """O código é o do saldo. A data e os demais campos são os da última alteração."""
        vinculos = self.vinculos_estoque(destino) if vinculos is None else vinculos
        donos = {ext: par for par, ext in vinculos.items()}
        pendencias = self._pendencias(destino, "estoque") if incluir_pendencias else {}
        ordenados = []
        for grupo in self.depositos_por_saldo() if grupos is None else grupos:
            ultimo = dict(grupo[-1])
            par = par_estoque(ultimo)
            codigo = vinculos.get(par) or min(l["external_id"].strip() for l in grupo)
            if donos.setdefault(codigo, par) != par:
                raise ValueError("O código de um saldo já identifica outra filial ou outro produto.")
            ultimo["external_id"] = codigo
            if cursor:
                chave = identificador("estoque", ultimo)
                pendencia = pendencias.get(chave)
                if pendencia and not (ja_recusadas and chave in ja_recusadas):
                    self._incluir_pendente(ultimo, pendencia, cursor)
                if marco(ultimo) <= marco(cursor):
                    continue
            ordenados.append([*grupo[:-1], ultimo])
        return sorted(ordenados, key=lambda grupo: marco(grupo[-1]))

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
            if res.rowcount == 1:
                self._reservar_instantes(destino, cad, envio.corpo or {})
                return True
            return False

    def confirmar_envio(self, destino: str, cad: str, chave: str, lote_id: str) -> None:
        with self.con:
            self.con.execute("UPDATE envios_lotes SET lote_id=? WHERE destino=? AND cadastro=? AND chave=? AND corpo IS NOT NULL",
                             (lote_id, destino, cad, chave))

    def _conciliar_linhas(self, destino: str, cad: str, registros: list[dict], resultado: dict) -> None:
        if resultado.get("status") not in ("concluido", "concluido_com_erros", "aguardando_confirmacao"):
            return
        falhas = recusas(registros, resultado)
        cursor = resultado.get("cursor")
        self._reservar_instantes(destino, cad, {"cursor": cursor})
        pendentes = self._pendencias(destino, cad)
        saldos = {}
        contagens = resultado.get("contagens") or {}
        ambiguo = contagens.get("obsoletas") or contagens.get("duplicadas_no_lote")
        for i, reg in enumerate(registros):
            chave = identificador(cad, reg)
            if i in falhas:
                data = reg["alterado_em"]
                if cursor and marco(reg) <= marco(cursor):
                    data = depois_do_cursor(cursor)
                self.con.execute("""INSERT INTO pendencias_envio VALUES (?, ?, ?, ?)
                    ON CONFLICT(destino, cadastro, chave) DO UPDATE SET alterado_em=excluded.alterado_em""",
                    (destino, cad, chave, data))
                continue
            # O ERP não devolve os índices de linhas obsoletas ou duplicadas.
            # Nesse caso não reconhecer uma correção nem reservar um ID por suposição.
            if ambiguo:
                continue
            if chave in pendentes:
                self.con.execute("DELETE FROM pendencias_envio WHERE destino=? AND cadastro=? AND chave=?",
                                 (destino, cad, chave))
            if cad == "estoque":
                saldos[par_estoque(reg)] = reg["external_id"]
        if saldos:
            self._vincular_saldos(destino, saldos)

    def encerrar_envio(self, destino: str, cad: str, envio: EnvioLote, recusado: bool, resultado: dict | None = None) -> None:
        with self.con:
            res = self.con.execute("UPDATE envios_lotes SET corpo=NULL, recusado=? WHERE destino=? AND cadastro=? AND chave=? AND corpo IS NOT NULL",
                                   (recusado, destino, cad, envio.chave))
            if res.rowcount and resultado is not None:
                if envio.corpo:
                    self._conciliar_linhas(destino, cad, envio.corpo["registros"], resultado)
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

    def lote_com_recusas(self, lote_id: str) -> bool:
        return bool(self.con.execute(
            """SELECT 1 FROM historico WHERE lote_id=?
               AND (status IN ('concluido_com_erros','falhou')
                    OR (status IN ('aguardando_confirmacao','concluido') AND com_erro > 0))
               UNION ALL SELECT 1 FROM erros_linha WHERE lote_id=? LIMIT 1""", (lote_id, lote_id)
        ).fetchone())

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


def registro_tem_erro(item: dict) -> bool:
    status = str(item.get("status") or "")
    if status.startswith("pre_condicao") or status == "nao_aplicavel":
        return False
    if status in ("falhou", "concluido_com_erros", "consulta_recusada", "escopo_insuficiente",
                  "modulo_inativo", "empresa_inativa"):
        return True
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
    total_erros = sum(1 for item in itens if registro_tem_erro(item))
    nao_aplicaveis = sum(1 for item in itens if item.get("status") == "nao_aplicavel")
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
        f"Não aplicáveis      : {nao_aplicaveis}",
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
        status = "Não aplicável" if item.get("status") == "nao_aplicavel" else item.get("status") or "-"
        status = _sanitizar_texto_exportacao(status, segredos)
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
