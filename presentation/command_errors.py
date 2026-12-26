"""User texts for the failures of screen commands."""

# Failures a command reports next to its form instead of raising them further.
COMMAND_FAILURES = (ValueError, ArithmeticError, TypeError, StopIteration, IndexError)

_MESSAGES = {
    'Expected a valid calendar month YYYY-MM': 'Вкажіть дійсний календарний місяць у форматі РРРР-ММ.',
    'Month precedes migration cutover': 'Вказаний місяць передує перенесенню даних оселі.',
    'Foreign stream': 'Лічильник недоступний у цій оселі.',
    'Stream is inactive; use lifecycle resumption': 'Облік за лічильником призупинено. Відновіть послугу.',
    'Duplicate opening stream': 'Вкажіть початкові показники кожного лічильника один раз.',
    'Legacy activated stream requires reviewed migration': 'Перевірте перенесення даних лічильника.',
    'Boundary precedes persisted stream history': 'Вказаний місяць передує збереженим показникам.',
    'Stream revision changed': 'Лічильник змінився. Відкрийте форму знову.',
    'Stream already has an open episode': 'Початкові показники вже збережено.',
    'Every endpoint must contain all stream channels': 'Вкажіть показники для всіх зон.',
    'Change interrupts recorded meter history': 'Зміна перериває збережену історію лічильника.',
    'Cannot submit the final meter period': 'Останній період обліку недоступний для подання.',
    'No eligible meter opening': 'Для цього лічильника неможливо додати початкові показники.',
}
_DETAILED = (
    'Change interrupts recorded meter history', 'Cannot submit the final meter period', 'No eligible meter opening',
)


def command_error_message(error: Exception) -> str:
    message = str(error)
    if message in _MESSAGES:
        return _MESSAGES[message]
    for prefix in _DETAILED:
        if message.startswith(prefix + ' '):
            return _MESSAGES[prefix]
    return message or 'Оберіть необхідні дані перед продовженням'
