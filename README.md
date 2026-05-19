# Polymarket research

Proyecto local para investigar mercados públicos de Polymarket, sobre todo deportes y BTC 5m Up/Down.

La idea es simple: juntar datos públicos, mirar order books, probar hipótesis en paper y entender si hay patrones interesantes antes de pensar en cualquier cosa más seria.

## Importante

Esto es **research-only**.

No hay:

- wallet
- private keys
- auth de trading
- órdenes reales
- broker
- trading real

Todo lo que parece trading es simulación/paper. Las entradas paper usan ask, las salidas usan bid y si no hay tamaño suficiente arriba del book se marca como rejected. Nada de fills inventados.

## Qué hay adentro

```text
config/        configs del proyecto
src/pm_sports/ código principal
scripts/       runners y monitores locales
tests/         tests offline
data/          datos locales, ejemplos y outputs
notebooks/     exploración/manual research
docs/          notas del proyecto
```

Partes principales:

- `src/pm_sports/research/crypto_5m/`: research BTC 5m Up/Down.
- `scripts/watch_crypto_5m_overreaction_live.py`: monitor live local con dashboard paper.
- `scripts/run_crypto_5m_overreaction_observer.py`: observer/replay BTC 5m.
- `src/pm_sports/research/near_certain/`: research de mercados near-certain.
- `src/pm_sports/research/smart_wallets/`: research descriptivo de wallets públicas.
- `src/pm_sports/research/esports/`: research de esports y odds externas.

## Setup rápido

```bash
git clone <repo-url>
cd polymarket_sports_research
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
```

Opcional:

```bash
cp .env.example .env
```

No subas `.env`. Si necesitás keys de proveedores externos, van localmente ahí.

## Tests

```bash
python3 -m pytest
```

Suite BTC 5m:

```bash
python3 -m pytest \
  tests/test_crypto_5m_discovery.py \
  tests/test_crypto_5m_orderbook.py \
  tests/test_crypto_5m_price_to_beat.py \
  tests/test_crypto_5m_overreaction.py \
  tests/test_crypto_5m_diagnostics.py \
  tests/test_crypto_5m_k_capture.py \
  tests/test_crypto_5m_paper.py \
  tests/test_crypto_5m_live_watch.py
```

## Comandos útiles

Smoke test local:

```bash
PYTHONPATH=src python3 -m pm_sports.cli smoke-test
```

BTC 5m live monitor:

```bash
PYTHONPATH=src python3 scripts/watch_crypto_5m_overreaction_live.py
```

BTC 5m observer corto:

```bash
PYTHONPATH=src python3 scripts/run_crypto_5m_overreaction_observer.py \
  --duration-minutes 15 \
  --output-dir data/reports/crypto_5m/overreaction/smoke \
  --poll-orderbook-seconds 1 \
  --use-rtds
```

Recolectar public/read-only market data:

```bash
PYTHONPATH=src python3 -m pm_sports.cli collect-markets \
  --sports-only \
  --football-only \
  --market-limit 100
```

Recolectar order books públicos/read-only:

```bash
PYTHONPATH=src python3 -m pm_sports.cli collect-orderbooks \
  --sports-only \
  --football-only \
  --market-limit 100 \
  --orderbook-limit 50
```

Market quality:

```bash
PYTHONPATH=src python3 -m pm_sports.cli market-quality
```

Real-data smoke acotado, también public/read-only market data:

```bash
PYTHONPATH=src python3 -m pm_sports.cli real-data-smoke-test --market-limit 50 --orderbook-limit 10
```

## Datos y Git

No se suben datos pesados ni outputs locales:

- `data/raw/`
- `data/processed/`
- `data/reports/`
- `data/cache/`
- `.env`
- `.venv/`

Sí se pueden subir fixtures chicos en `data/examples/` o CSVs manuales chicos si sirven para tests/research.

## Cómo trabajar desde varias máquinas

```bash
git pull --rebase
# trabajar
git status
python3 -m pytest
git add <files>
git commit -m "tipo: descripción corta"
git push
```

Ejemplos de commits:

```text
feat: add btc 5m diagnostic report
fix: correct paper fill rejection logic
docs: simplify readme
chore: update fixtures
```

Eso es todo. La regla grande es: primero research limpio y reproducible; después recién se evalúa si algo merece más profundidad.
