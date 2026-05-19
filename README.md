# Polymarket research

Proyecto para investigar mercados públicos de Polymarket, sobre todo deportes y BTC 5m Up/Down.

La idea es sencilla: guardar datos públicos, mirar libros de órdenes, probar hipótesis en paper y entender si hay patrones interesantes antes de plantear nada más serio.

## Importante

Esto es solo investigación.

No hay:

- wallet
- claves privadas
- autenticación de trading
- órdenes reales
- broker
- trading real

Todo lo que parece trading es simulación en paper. Las entradas simuladas usan el ask, las salidas usan el bid y, si no hay tamaño suficiente en la mejor oferta, la señal se marca como rechazada. No se inventan fills.

## Estructura

```text
config/        configuración del proyecto
src/pm_sports/ código principal
scripts/       monitores y runners locales
tests/         pruebas offline
data/          ejemplos, datos locales y salidas generadas
notebooks/     exploración manual
docs/          notas del proyecto
```

Partes principales:

- `src/pm_sports/research/crypto_5m/`: investigación BTC 5m Up/Down.
- `scripts/watch_crypto_5m_overreaction_live.py`: monitor local con dashboard paper.
- `scripts/run_crypto_5m_overreaction_observer.py`: observer/replay BTC 5m.
- `src/pm_sports/research/near_certain/`: investigación de mercados near-certain.
- `src/pm_sports/research/smart_wallets/`: investigación descriptiva de wallets públicas.
- `src/pm_sports/research/esports/`: investigación de esports y cuotas externas.

## Instalación rápida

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

No subas `.env`. Si necesitas claves de proveedores externos, van solo en tu máquina.

## Datos y Git

No se suben datos pesados ni salidas locales:

- `data/raw/`
- `data/processed/`
- `data/reports/`
- `data/cache/`
- `.env`
- `.venv/`

Sí se pueden subir fixtures pequeños en `data/examples/` o CSVs manuales pequeños si ayudan a reproducir una investigación.

## Trabajo desde varias máquinas

Flujo normal:

```bash
git pull --rebase
# trabajar
git status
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

La regla general: primero investigación limpia y reproducible; después ya se decidirá si alguna idea merece más profundidad.
