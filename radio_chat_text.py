"""Share radio administrator labels without transforming participant-controlled text."""
TEXT = {
    'Wi-Fi radio API is not encrypted. Use USB/COM or a trusted local network. Radio PKI does not protect this connection.': ('API радио по Wi-Fi не зашифрован. Используйте USB/COM или доверенную локальную сеть. Радио-PKI не защищает это соединение.', 'Wi-Fi 无线电 API 未加密。请使用 USB/COM 或可信局域网。无线电 PKI 不保护此连接。', 'رابط رادیو از طریق Wi-Fi رمزگذاری نمی\u200cشود. از USB/COM یا شبکه محلی مورد اعتماد استفاده کنید. PKI رادیویی از این اتصال محافظت نمی\u200cکند.'),
    'Clear conversation': ('Очистить беседу', '清除会话', 'پاک کردن گفتگو'),
    'Meshtastic chat': ('Чат Meshtastic', 'Meshtastic 聊天', 'گفتگوی Meshtastic'),
    'Radio connection': ('Подключение к радио', '无线电连接', 'اتصال رادیو'),
    'Recipient': ('Получатель', '接收方', 'گیرنده'),
    'Filter': ('Фильтр', '筛选', 'فیلتر'),
    'Use bridge radio': ('Использовать радио моста', '使用桥接无线电', 'استفاده از رادیوی پل'),
    'Disconnect': ('Отключиться', '断开连接', 'قطع اتصال'),
    'Read channels and nodes': ('Прочитать каналы и узлы', '读取频道和节点', 'خواندن کانال‌ها و گره‌ها'),
    'Channel': ('Канал', '频道', 'کانال'),
    'Direct message': ('Личная беседа', '私信', 'پیام خصوصی'),
    'Recipient name or ID': ('Имя или ID получателя', '接收方名称或 ID', 'نام یا شناسه گیرنده'),
    'Select recipient': ('Выберите получателя', '选择接收方', 'انتخاب گیرنده'),
    'Not connected': ('Нет связи', '未连接', 'متصل نیست'),
    'Connected': ('Подключено', '已连接', 'متصل'),
    'Pair radio in Windows Bluetooth settings': ('Выполните сопряжение радио в настройках Bluetooth Windows', '请在 Windows 蓝牙设置中配对无线电', 'رادیو را در تنظیمات بلوتوث ویندوز جفت کنید'),
    'Operation failed': ('Операция не выполнена', '操作失败', 'عملیات ناموفق بود'),
    'Wait 10 seconds between radio sends': ('Пауза между отправками — 10 секунд', '发送间隔为 10 秒', 'فاصله ارسال ۱۰ ثانیه است'),
    'Radio busy': ('Радиоканал занят', '无线电信道繁忙', 'کانال رادیویی مشغول است'),
    'Radio changed': ('Выбранное радио изменилось', '所选无线电已更改', 'رادیوی انتخاب‌شده تغییر کرده است'),
    'Private recipient key changed or unavailable': ('Ключ получателя изменился или недоступен', '接收方密钥已更改或不可用', 'کلید گیرنده تغییر کرده یا در دسترس نیست'),
    'Channel unavailable': ('Канал недоступен', '频道不可用', 'کانال در دسترس نیست'),
    'submitted': ('Передано радиодрайверу', '已提交至无线电驱动', 'به راه‌انداز رادیو تحویل شد'),
    'acknowledged': ('Подтверждено радио', '无线电已确认', 'رادیو تأیید کرد'),
    'rejected': ('Радио отклонило отправку', '无线电拒绝发送', 'رادیو ارسال را رد کرد'),
    'uncertain': ('Результат отправки неизвестен', '发送结果未知', 'نتیجه ارسال نامشخص است'),
    'received': ('Получено', '已收到', 'دریافت شد'),
    'submitting': ('Отправка', '正在发送', 'در حال ارسال'),
}


def extra(language):
    """Return fixed labels for one supported application locale."""
    index = ('ru', 'zh', 'fa').index(language)
    return {key: values[index] for key, values in TEXT.items()}

TEXT.update({'Received by recipient radio (ACK)': ('Получено радиостанцией получателя (ACK)', '接收方无线电已收到（ACK）', 'رادیوی گیرنده دریافت را تأیید کرد (ACK)'), 'Waiting for recipient radio ACK': ('Ожидается ACK радиостанции получателя', '正在等待接收方无线电的 ACK', 'در انتظار تأیید رادیوی گیرنده'), 'Delivery confirmation not received': ('Подтверждение доставки не получено', '尚未收到送达确认', 'تأیید تحویل دریافت نشده است'), 'Submitted to radio driver': ('Передано радиодрайверу', '已提交至无线电驱动', 'به راه\u200cانداز رادیو تحویل شد')})


def delivery_status(row, private=False, now=None):
    """Describe actual radio receipt evidence; a missing ACK is not proof of failed delivery."""
    import time
    status = row.get('status', '')
    if row.get('outgoing') and private and status == 'submitted':
        current = time.time() if now is None else now
        return ('Delivery confirmation not received' if current - row.get('created', current) >= 300
                else 'Waiting for recipient radio ACK')
    return {'acknowledged': 'Received by recipient radio (ACK)',
            'submitted': 'Submitted to radio driver',
            'uncertain': 'Delivery confirmation not received'}.get(status, status)
