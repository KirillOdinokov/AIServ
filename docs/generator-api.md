# Generator API v1

Публичный API для агентов и сайтов. Работает через существующий GPU-генератор
(`/home/kirill/flux`), включая локальные модели и Nano Banana.

## Авторизация

Ключ API — файл `/home/kirill/flux/api_keys.txt`, формат строк:

```
<key>|<название>
```

Передавайте ключ одним из способов:

```http
X-API-Key: <key>
```

или:

```http
Authorization: Bearer <key>
```

`GET /api/v1` — информация о версии и доступных моделях.

## Создание задачи

`POST /api/v1/generate` — JSON, возвращает `202` и объект задачи.

Общие поля:

| Поле | Описание |
|---|---|
| `mode` | `text`, `batch`, `upscale`, `reference`, `storage`, `search` |
| `prompt` | промпт (для одиночной генерации) |
| `prompts` | массив промптов (для массовой генерации) |
| `items` | массив объектов `{prompt, title, image_url, image_base64, ref_type}` |
| `title` | название товара/объекта |
| `site` | название сайта для брендинга (reference/storage) |
| `image_url` | URL исходного изображения |
| `image_base64` | изображение в base64 (можно data URL) |
| `models` | массив ID моделей; по умолчанию `flux2-klein-4b` |
| `copies` | копий на позицию, 1–24 |
| `aspect_ratio` | `1:1`, `16:9`, `9:16`, `4:3`, `3:4`, `3:2`, `2:3`, `21:9` |
| `resolution` | `1k`, `2k`, `4k` (для Nano Banana) |
| `ref_type` | для reference: `standart`, `storage`, `post_image`, `application`, `clean` |
| `width`, `height` | точный размер для локальных моделей |

### Режимы

- `text` — обычная генерация по промпту.
- `batch` — массовая генерация по `prompts` или `items`.
- `upscale` — обработка исходного изображения: `image_url`/`image_base64`.
- `reference` — генерация по исходнику и промпту/`ref_type`.
- `storage` — складская сцена, `ref_type=storage`.
- `search` — сначала ищет изображение по `title`/`prompt` через Яндекс.Картинки, затем генерирует по нему.

Исключены интерьер и «Тачки»: отдельных режимов для них нет.

### Примеры

Одиночная генерация:

```bash
curl -X POST "https://ai.enix.ru:10443/api/v1/generate" \
  -H "X-API-Key: <key>" -H "Content-Type: application/json" \
  -d '{"mode":"text","prompt":"Красный строительный шлем на белом фоне","models":["flux2-klein-4b"]}'
```

Массово по промтам:

```json
{
  "mode": "batch",
  "prompts": ["промпт 1", "промпт 2"],
  "models": ["flux2-klein-4b"],
  "copies": 1,
  "aspect_ratio": "1:1"
}
```

Ссылка на товар + склад:

```json
{
  "mode": "storage",
  "title": "Огнетушитель ОП-4",
  "site": "example.ru",
  "image_url": "https://example.ru/product.jpg",
  "models": ["flux2-klein-4b"],
  "ref_type": "storage"
}
```

Upscale:

```json
{
  "mode": "upscale",
  "image_url": "https://example.ru/photo.jpg",
  "prompt": "Сделай фотореалистичное изображение, сохрани объект",
  "models": ["flux2-klein-4b"]
}
```

## Статус и результаты

`GET /api/v1/jobs/<id>` — статус, промты, модели и массив `images`.
Каждый элемент `images` содержит публичный `url` результата, модель и параметры.

`GET /api/v1/jobs` — последние задачи этого ключа.

`POST /api/v1/jobs/<id>/cancel` — отмена.

## Визирование

Если в запросе есть платные модели Nano Banana и общее число кадров
(`позиции × копии × модели`) **больше 100**, задача не запускается сразу,
а получает статус `pending_approval`.

Заявки видны в веб-интерфейсе: **Генерация изображений → Визирование**
(`/approvals`). В конце карточки с промтами — кнопки **«Принять»** и
**«Отклонить»**. После «Принять» задача ставится в очередь и запускается.

Локальные модели и платные запросы до 100 кадров запускаются автоматически.

## Публичные ссылки

Результаты доступны без авторизации по ссылкам вида:

```
https://ai.enix.ru:10443/public/gen/<job_id>/output/<файл>
```

`job_id` — случайный, ссылка фактически является секретом задачи.
