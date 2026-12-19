<p align="center">
  <a id="top"></a>
  <picture>
    <source media="(max-width: 576px) and (prefers-color-scheme: light)" srcset="docs/readme/compact-light.svg">
    <source media="(max-width: 576px)" srcset="docs/readme/compact.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/readme/cover-light.svg">
    <img src="docs/readme/cover.svg" alt="Gifts Market · Offer Bot — Предложения для NFT" width="100%">
  </picture>
</p>

<p align="center">
  <a href="#start"><img src="docs/readme/start-rose.svg" alt="Запуск" width="112"></a> &nbsp;
  <a href="https://github.com/rnsnwk-afk/gifts-market-bot/archive/refs/heads/main.zip"><img src="docs/readme/zip.svg" alt="Скачать ZIP" width="147"></a> &nbsp;
  <a href="https://rnsnwk-afk.github.io/gifts-market-bot/"><img src="docs/showcase/site.svg" alt="Обзор" width="115"></a>
</p>

<p align="center"><strong>Маркет подарков Telegram с конструктором управляемых ботов</strong></p>

<p align="center">
  <a href="https://github.com/rnsnwk-afk/gifts-market-bot/actions/workflows/tests.yml"><img src="https://github.com/rnsnwk-afk/gifts-market-bot/actions/workflows/tests.yml/badge.svg" alt="tests"></a>
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/aiogram-3.x-2CA5E0?logo=telegram&logoColor=white" alt="aiogram 3">
  <img src="https://img.shields.io/badge/aiohttp-2C5BB4?logo=aiohttp&logoColor=white" alt="aiohttp">
  <img src="https://img.shields.io/badge/SQLite-003B57?logo=sqlite&logoColor=white" alt="SQLite">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-View_and_Reference-lightgrey" alt="View and Reference License"></a>
</p>

<p align="center">
  <a href="#stats">Статистика</a> · <a href="https://github.com/rnsnwk-afk/gifts-market-bot/discussions">Обсуждения</a> · <a href="https://github.com/rnsnwk-afk/gifts-market-bot/releases">Релизы</a>
</p>

<p align="center">
  <a href="https://rnsnwk-afk.github.io/gifts-market-bot/#flow"><picture><source media="(prefers-color-scheme: light)" srcset="docs/showcase/demo-light.svg"><img src="docs/showcase/demo.svg" alt="Ссылка NFT → Цена → Офер" width="100%"></picture></a>
</p>

## <a><img src="docs/readme/gift.svg" width="35" alt="" align="absmiddle"></a>О проекте

Бот отвечает текстом оффера на исходящее сообщение владельца подключённого Telegram Business-аккаунта. В сообщении должны быть ссылка NFT, язык и цена, например `https://t.me/nft/AbCdEf ru 10 rub` или `https://t.me/nft/AbCdEf en 100 stars`. Если язык не указан, используется русский. Поддерживаются `gram`, `stars` и `rub`.

Для уникального подарка из профиля собеседника доступна короткая команда `main 1 7777`: первый NFT за 7777 Stars. `main 2 7777 gram` выбирает второй NFT и цену в Gram. Номера соответствуют порядку уникальных подарков, возвращаемому Telegram Bot API по дате отправки; закреплённый порядок в приложении может отличаться. Если Telegram не знает собеседника для этого бота, он должен сначала открыть бота через `/start`; иначе используйте NFT-ссылку.

Шаблоны оферов находятся в [data/offer_template.txt](data/offer_template.txt) и [data/offer_template_en.txt](data/offer_template_en.txt). В них доступны `{user}`, `{link}` и `{price}`.

## <a><img src="docs/readme/people.svg" width="35" alt="" align="absmiddle"></a>Бесплатный доступ и контроль оферов

Бесплатное использование можно ограничить участием в вашей группе. Укажите ссылку на неё в `REQUIRED_GROUP_LINK`, добавьте бота в группу и выдайте ему права администратора для проверки членства. В личном чате пользователь вступает в группу и нажимает «Я вступил(а), проверить». Членство проверяется при запуске и перед отправкой офера. Для корректной проверки боту нужны права администратора в группе. Идентификатор группы хранится в `data/business_bot.sqlite3`.

Каждый отправленный офер появляется у администратора как карточка-лот. Карточка обновляется при принятии, отклонении или подтверждении передачи NFT. Команда `/stats` показывает сводку.

Роли и списки доверенных аккаунтов задаются переменными `ADMIN_ID`, `ADMIN_IDS`, `TEST_PREVIEW_ADMIN_IDS`, `STANDARD_OFFER_USER_IDS`, `MAINTENANCE_BYPASS_USER_IDS` и `MAINTENANCE_OFFER_USER_IDS` в `.env`.

Суффиксы `2` и `3` доступны всем пользователям с активным доступом к боту, наличие Premium не требуется. Суффикс `2` запрашивает rich-формат; если Telegram его не принимает, бот отправляет обычный офер. Суффикс `3` отправляет карточку в стиле `/test2`: при Premium используются настроенные эмодзи, без Premium — карточка с маркерами. Администратор может настроить эмодзи карточки и кнопок командами `/testemoji` и `/priceemoji`; настройки общие для обоих ботов. Команда `/maintenance on` закрывает оба бота для новых действий пользователей; дополнительные права аккаунтов настраиваются через переменные `MAINTENANCE_BYPASS_USER_IDS` и `MAINTENANCE_OFFER_USER_IDS`. Кнопки уже созданных оферов (принять, закрыть, отметить передачу и подтвердить получение) продолжают работать. Команда `/maintenance off` снова открывает доступ. Режим общий для бесплатного и платного ботов и сохраняется после перезапуска.

После отметки продавца покупатель подтверждает получение NFT в личном чате с ботом. После подтверждения сделка отмечается как завершённая, а администратор получает уведомление для отдельного расчёта.

Инструкция с примерами для покупателей находится в [BUYER_MANUAL.md](BUYER_MANUAL.md).


<a id="start"></a>

## <a><img src="docs/readme/terminal.svg" width="35" alt="" align="absmiddle"></a>Запуск

1. Укажите `BOT_TOKEN` в `.env`.
2. Выполните `pip install -r requirements.txt`.
3. Запустите `python bot.py`.

## <a><img src="docs/readme/robot.svg" width="35" alt="" align="absmiddle"></a>Отдельный платный бот

Для второго экземпляра укажите `PAID_BOT_TOKEN` и `XROCKET_API_TOKEN` в `.env`, затем запустите `python paid_bot.py`. Он использует отдельную базу в `data_paid/`, открывает доступ после разовой оплаты 1 TON через xRocket Pay и не проверяет обязательную группу. После принятия офера продавец получает кнопку `tg://send_gift` для передачи NFT покупателю.

## <a><img src="docs/readme/terminal.svg" width="35" alt="" align="absmiddle"></a>Автозапуск в окружении

В `.env.example` добавлены настройки главного бота: `MASTER_BOT_TOKEN` и `MANUAL_URL`. Скопируйте пример в `.env`, заполните токен главного бота и при желании ссылку на руководство. Токены дочерних ботов хранятся зашифрованными в `data/master_bots.sqlite3`; ключ шифрования автоматически создаётся в `data/master_bot.key`. Сохраните оба файла: без ключа сохранённые токены нельзя расшифровать.

В настройках главного бота в мини-приложении @BotFather включите **Bot Management Mode**. Без этого Telegram не разрешит пользователям создавать дочерние боты. При создании Telegram сам показывает пользователю форму имени и username; токен передаётся главному боту через Bot API и не запрашивается у пользователя.

Главное меню даёт создать бесплатного или платного бота. Бесплатный профиль использует проверку обязательной группы. В платном профиле пользователь каждого созданного бота оплачивает доступ по действующему тарифу 1 TON через xRocket. Разрешение именно на создание платного профиля администратор главного бота выдаёт командами `/paid_access ID` и отзывает командой `/paid_noaccess ID`. Пользователь может посмотреть свои боты командой `/mybots`, администратор — общий список командой `/bots`. Команда `/token_reset BOT_ID` отзывает токен выбранного дочернего бота и перезапускает его на новом токене.

Каждый созданный бот запускается отдельным процессом с собственной базой, сохраняя текущую логику оферов; журнал сделок продолжает приходить на настроенный `ADMIN_ID`. Процессы управляются вместе с главным ботом через `botctl.sh`. При входе в интерактивную оболочку Bash запускаются бесплатный, платный и главный боты (главный — если заполнен `MASTER_BOT_TOKEN`). Статус и управление доступны через `./botctl.sh status`, `./botctl.sh start`, `./botctl.sh stop` и `./botctl.sh restart`.


## <a><img src="docs/readme/scroll.svg" width="35" alt="" align="absmiddle"></a>Лицензия

Проект опубликован по лицензии **View and Reference License**. Код можно просматривать и изучать для личных некоммерческих образовательных целей. Лицензия не разрешает копировать, изменять, распространять или использовать код в коммерческих продуктах без письменного разрешения правообладателя. Полный текст условий — в файле [LICENSE](LICENSE).

---

<p align="center">
  <a href="https://t.me/cunemu"><img src="docs/readme/dm-rose.svg" alt="Написать в Telegram" width="222"></a>
</p>

<p align="center">
  <img src="docs/showcase/line.svg" alt="" width="100%">
</p>

<a id="stats"></a>

<details>
<summary><strong>Статистика проекта · языки, коммиты и календарь</strong></summary>

<p align="center">
  <a href="https://github.com/rnsnwk-afk/gifts-market-bot/stargazers"><img src="https://img.shields.io/github/stars/rnsnwk-afk/gifts-market-bot?style=flat&amp;label=%D0%B7%D0%B2%D1%91%D0%B7%D0%B4%D1%8B&amp;labelColor=202E3D&amp;color=ff93af" alt="Звёзды GitHub"></a>
  <a href="https://github.com/rnsnwk-afk/gifts-market-bot/forks"><img src="https://img.shields.io/github/forks/rnsnwk-afk/gifts-market-bot?style=flat&amp;label=%D1%84%D0%BE%D1%80%D0%BA%D0%B8&amp;labelColor=202E3D&amp;color=ff93af" alt="Форки GitHub"></a>
  <a href="https://github.com/rnsnwk-afk/gifts-market-bot/commits/main/"><img src="https://img.shields.io/github/last-commit/rnsnwk-afk/gifts-market-bot/main?style=flat&amp;label=%D0%BA%D0%BE%D0%BC%D0%BC%D0%B8%D1%82&amp;labelColor=202E3D&amp;color=ff93af" alt="Последнее изменение в main"></a>
  <a href="https://github.com/rnsnwk-afk/gifts-market-bot/tree/main"><img src="https://img.shields.io/github/repo-size/rnsnwk-afk/gifts-market-bot?style=flat&amp;label=%D1%80%D0%B0%D0%B7%D0%BC%D0%B5%D1%80&amp;labelColor=202E3D&amp;color=ff93af" alt="Размер репозитория"></a>
  <a href="https://github.com/rnsnwk-afk/gifts-market-bot/releases"><img src="https://img.shields.io/github/downloads/rnsnwk-afk/gifts-market-bot/total?style=flat&amp;label=%D0%B7%D0%B0%D0%B3%D1%80%D1%83%D0%B7%D0%BA%D0%B8&amp;labelColor=202E3D&amp;color=ff93af" alt="Загрузки вложений релизов"></a>
  <a href="https://github.com/rnsnwk-afk/gifts-market-bot/actions"><img src="https://github.com/rnsnwk-afk/gifts-market-bot/actions/workflows/pages/pages-build-deployment/badge.svg" alt="Публикация сайта"></a>
</p>

<p align="center">
  <a href="https://rnsnwk-afk.github.io/gifts-market-bot/#stats"><picture><source media="(prefers-color-scheme: light)" srcset="docs/showcase/chart-light.svg"><img src="docs/showcase/chart.svg" alt="7 коммитов в main. Языки проекта — Python, Shell" width="100%"></picture></a>
</p>

<p align="center">
  <a href="https://rnsnwk-afk.github.io/gifts-market-bot/#stats"><picture><source media="(prefers-color-scheme: light)" srcset="docs/showcase/grid-light.svg"><img src="docs/showcase/grid.svg" alt="Календарь активности. Активных дней — 2, рекорд подряд — 1" width="100%"></picture></a>
</p>

<p align="center">
  <a href="https://rnsnwk-afk.github.io/gifts-market-bot/#stats"><picture><source media="(prefers-color-scheme: light)" srcset="docs/showcase/events-light.svg"><img src="docs/showcase/events.svg" alt="Коммиты за последние 30 дней — 7" width="100%"></picture></a>
</p>

<p align="center">
  <a href="https://github.com/rnsnwk-afk/gifts-market-bot/tree/main"><picture><source media="(prefers-color-scheme: light)" srcset="docs/showcase/terminal-light.svg"><img src="docs/showcase/terminal.svg" alt="Клонировать gifts-market-bot через Git" width="100%"></picture></a>
</p>

Данные на 19 декабря 2026 г. Учтены коммиты в [основной ветке](https://github.com/rnsnwk-afk/gifts-market-bot/commits/main/). Доли языков рассчитаны по объёму кода в GitHub Linguist.

<p align="center">
  <a href="https://rnsnwk-afk.github.io/gifts-market-bot/#stats">Статистика на сайте</a> · <a href="https://github.com/rnsnwk-afk/gifts-market-bot/activity">Активность</a> · <a href="https://github.com/rnsnwk-afk/gifts-market-bot/actions">Сборки</a> · <a href="https://github.com/rnsnwk-afk/gifts-market-bot/releases">Релизы</a>
</p>

</details>

<p align="center">
  <a href="https://rnsnwk-afk.github.io/rnsnwk-afk/"><picture><source media="(prefers-color-scheme: light)" srcset="docs/showcase/chase-light.svg"><img src="docs/showcase/chase.svg" alt="Все проекты severom" width="100%"></picture></a>
</p>

<p align="center">
  <a href="https://github.com/rnsnwk-afk/gifts-market-bot/discussions"><img src="docs/showcase/discuss.svg" alt="Обсудить" width="133"></a> &nbsp; <a href="https://github.com/rnsnwk-afk/gifts-market-bot/releases/tag/showcase-2026.12"><img src="docs/showcase/assets.svg" alt="Оформление" width="161"></a>
</p>

<p align="center">
  <a href="https://rnsnwk-afk.github.io/rnsnwk-afk/">Портфолио</a> · <a href="https://github.com/rnsnwk-afk/gifts-market-bot/releases">Релизы</a> · <a href="LICENSE">Лицензия</a> · <a href="docs/showcase/README.md">Об оформлении</a>
</p>

<p align="center">
  <a href="#top"><picture><source media="(prefers-color-scheme: light)" srcset="docs/showcase/footer-light.svg"><img src="docs/showcase/footer.svg" alt="Наверх" width="100%"></picture></a>
</p>
