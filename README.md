# routervpn-warp-pool

Автоматический генератор WARP-конфигов по странам для [RouterVPN](../) — бесплатно, на GitHub Actions.

## Что делает

Каждые 2 часа (и по кнопке Actions → WARP pool → Run workflow):

1. регистрирует/ротирует бесплатный ключ Cloudflare WARP через официальный API (warpscout register);
2. сканирует endpoint'ы WARP (AmneziaWG) по странам RU, Европа, Латинская Америка;
3. измеряет tunnel ping, потери и скорость загрузки (Mbps);
4. пишет `pool.json` — лучшие (до 3 на страну) endpoint'ы с готовыми AmneziaWG-конфигами.

## Данные

- `pool.json` — пул: `countries` (сводка) и `entries` (endpoint, node, city, ping, loss, speed, config).
- `account.json` — бесплатный WARP-аккаунт (id/token/ключи), ротируется при каждом запуске.

## Источник данных

- WARP API: `https://api.cloudflareclient.com/v0i1909051800` (POST /reg, PATCH /reg/{id}).
- Сканер: [vernette/warpscout](https://github.com/vernette/warpscout) (v0.19.0), -p awg -P -speed -country …
- Гео определяется по крайнему узлу Cloudflare (NODE/LOCATION), `-country` фильтрует по стране узла.

## Формат config

Готовый AmneziaWG `.conf` (Address 172.16.0.2/32, PrivateKey, DNS, Jc/Jmin/Jmax, I1, Peer WARP).
Импортируется в AmneziaWG / AmneziaVPN и в RouterVPN.

## Локальный запуск

```
python3 scripts/build_pool.py
```

Нужны: Python 3.10+, curl/urllib, UNIX. warpscout скачается сам.
