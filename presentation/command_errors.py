"""User texts for the failures of screen commands.

Storage and domain messages stay in English for tests and callers. A message absent here names
a state no choice, entry or outdated form of a screen can cause.
"""

# Failures a command reports next to its form instead of raising them further.
COMMAND_FAILURES = (ValueError, ArithmeticError, TypeError, StopIteration, IndexError)

_SERVICE_CHANGED = 'Послуга змінилася. Відкрийте форму знову.'
_SETTINGS_CHANGED = 'Налаштування змінилися. Відкрийте форму знову.'
_METER_CHANGED = 'Лічильник змінився. Відкрийте форму знову.'
_SAVED_CHARGES = 'Ця зміна зачіпає збережені нарахування. Оберіть інший місяць.'
_SAVED_READINGS = 'Показники за вказаний місяць уже збережено. Оберіть інший місяць.'
_NONNEGATIVE_READINGS = 'Вкажіть невід’ємні показники для всіх зон.'
_FINAL_READINGS_FIRST = 'Спочатку подайте кінцеві показники попереднього періоду обліку.'
_QUANTITY_TARIFF = 'Тариф із ручним обсягом більше не підтримується. Оберіть інший тариф.'

_MESSAGES = {
    'Workspace selection changed; reopen the form': 'Робочий простір змінився; відкрийте форму знову',
    'Expected a valid calendar month YYYY-MM': 'Вкажіть дійсний календарний місяць у форматі РРРР-ММ.',
    'A nonempty name is required': 'Заповніть усі обов’язкові поля.',
    'No configuration at requested month': 'На вказаний місяць послугу ще не налаштовано. Оберіть інший місяць.',
    'Month precedes migration cutover': 'Вказаний місяць передує перенесенню даних оселі. Оберіть інший місяць.',
    # Services and their tariffs
    'Service revision changed': _SERVICE_CHANGED,
    'Service preparation changed': _SETTINGS_CHANGED,
    'Resumption preparation changed': _SETTINGS_CHANGED,
    'Activity would change a saved charge': _SAVED_CHARGES,
    'Assignment would change a saved charge': _SAVED_CHARGES,
    'Configuration change affects saved month': _SAVED_CHARGES,
    'Resumption affects saved charges': _SAVED_CHARGES,
    'New service affects saved household months': 'Ця зміна зачіпає збережений період оселі. Оберіть інший місяць.',
    'Service is already active': 'Послуга вже активна у вказаному місяці.',
    'Quantity configuration requires replacement': _QUANTITY_TARIFF,
    'Plan and payment supplier disagree': 'Тариф і платіжний рахунок належать різним постачальникам.',
    'Plan measurement structure is incompatible with preset': 'Тариф не підходить для цієї послуги. Оберіть інший тариф.',
    'Provider and household account disagree':
        'Особовий рахунок належить іншому постачальнику. Оберіть інший рахунок.',
    # Catalogue
    'Provider or service selection is inactive': 'Пропозицію вимкнено в каталозі. Оберіть іншого постачальника або послугу.',
    'Provider availability cutoff already exists': 'Припинення вже збережено. Відкрийте форму знову.',
    # Payment accounts
    'Provide both supplier and account number': 'Вкажіть і постачальника, і номер особового рахунку або залиште обидва поля порожніми.',
    'Choose a different payment account': 'Послуга вже використовує цей рахунок. Оберіть інший.',
    'Quantity or unresolved configuration requires replacement': _QUANTITY_TARIFF,
    'Payment requires today and a month after closure':
        'Облік за рахунком завершено. Записати оплату можна з наступного місяця та лише сьогоднішньою датою.',
    'Payment month must match payment date':
        'Облік за рахунком завершено. Вкажіть розрахунковий період, що відповідає місяцю оплати.',
    # Meters and readings
    'Foreign stream': 'Лічильник недоступний у цій оселі.',
    'Meter preparation changed': _METER_CHANGED,
    'Stream revision changed': _METER_CHANGED,
    'Action incompatible with meter state': _METER_CHANGED,
    'Stream is inactive; use lifecycle resumption': 'Облік за лічильником призупинено. Відновіть послугу.',
    'Stream already has an open episode': 'Початкові показники вже збережено.',
    'Duplicate opening stream': 'Вкажіть початкові показники кожного лічильника один раз.',
    'Complete explicit resumption opening required': 'Вкажіть початкові показники кожного лічильника.',
    'Every endpoint must contain all stream channels': 'Вкажіть показники для всіх зон.',
    'Readings must be finite nonnegative Decimal values': _NONNEGATIVE_READINGS,
    'Terminal readings must be finite nonnegative decimal values': _NONNEGATIVE_READINGS,
    'Readings must not decrease within an episode': 'Показник не може бути меншим за попередній.',
    'Final reading precedes saved month-end reading': 'Кінцевий показник менший за останній збережений.',
    'Final reading exceeds a later month-end reading': 'Кінцевий показник перевищує пізніший збережений.',
    'Reading conflicts with a dated terminal observation': 'Показник суперечить збереженому кінцевому показнику.',
    'Boundary precedes persisted stream history': 'Вказаний місяць передує збереженим показникам.',
    'Saved measurement months are immutable': _SAVED_READINGS,
    'Activated submitted months are immutable': _SAVED_READINGS,
    'Missing final collection month': _FINAL_READINGS_FIRST,
    'Final active endpoints required before resumption': _FINAL_READINGS_FIRST,
    'Legacy activated stream requires reviewed migration': 'Перевірте перенесення даних лічильника.',
}
# Messages that end with an identifier or a month.
_DETAILED = {
    'Change interrupts recorded meter history': 'Ця зміна перериває збережену історію лічильника. Оберіть інший місяць.',
    'Cannot submit the final meter period': 'Останній період лічильника вже недоступний для подання. Оберіть інший місяць.',
    'No eligible meter opening':
        'Для цього джерела неможливо додати початкові показники. Оберіть інше джерело або місяць.',
}
_CUTOFF_AFFECTS_CHARGE = 'Provider cutoff affects a saved charge for '
_UNAVAILABLE_FROM = 'Provider service is unavailable from '


def is_user_text(message: str) -> bool:
    """Whether a message is worded for the user; other messages are English."""
    letter = next((character for character in message if character.isalpha()), '')
    return '\u0400' <= letter <= '\u04ff'


def command_error_message(error: Exception) -> str:
    message = str(error)
    if message in _MESSAGES:
        return _MESSAGES[message]
    if message.startswith(_UNAVAILABLE_FROM):
        return (f'Пропозиція постачальника недоступна з {message.removeprefix(_UNAVAILABLE_FROM)}. '
                'Оберіть іншого постачальника.')
    if message.startswith(_CUTOFF_AFFECTS_CHARGE):
        return (f'Для послуги «{message.removeprefix(_CUTOFF_AFFECTS_CHARGE)}» вже збережено нарахування '
                'з цього місяця. Оберіть пізніший місяць.')
    for prefix, text in _DETAILED.items():
        if message == prefix or message.startswith(prefix + ' '):
            return text
    return message or 'Оберіть необхідні дані перед продовженням'
