"""User-facing feedback for catalogue operations."""


def catalogue_error_message(error: Exception) -> str:
    message = str(error)
    known = {
        'Provider already offers this type': 'Постачальник уже надає цей тип послуги.',
        'Unknown provider': 'Постачальника не знайдено. Оновіть вибір.',
        'Unknown or archived type': 'Тип послуги не знайдено або його архівовано.',
        'Unknown or inactive offering': 'Послугу постачальника не знайдено або вимкнено.',
        'Archived type': 'Тип послуги архівовано.',
        'Catalogue selection is inactive': 'Вибрану послугу вимкнено.',
        'Catalogue preparation changed': 'Дані каталогу змінилися. Повторіть перевірку.',
        'Catalogue identity exists or revision is not zero': 'Запис каталогу вже існує або його версія змінилася.',
        'Catalogue revision changed': 'Запис каталогу змінився. Оновіть дані.',
        'Invalid tariff rate': 'Некоректне значення тарифу.',
    }
    if message in known:
        return known[message]
    if any('\u0400' <= char <= '\u04ff' for char in message):
        return message
    return 'Не вдалося зберегти дані каталогу. Перевірте вибрані значення та повторіть спробу.'
