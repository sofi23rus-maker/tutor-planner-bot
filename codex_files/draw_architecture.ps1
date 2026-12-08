Add-Type -AssemblyName System.Drawing
$ErrorActionPreference = 'Stop'
$script:font = [Drawing.Font]::new('Arial', 21)
$script:small = [Drawing.Font]::new('Arial', 18)
$script:title = [Drawing.Font]::new('Arial', 30, [Drawing.FontStyle]::Bold)
$script:pen = [Drawing.Pen]::new([Drawing.Color]::Black, 2)
$script:arrow = [Drawing.Pen]::new([Drawing.Color]::Black, 2)
$script:cap = [Drawing.Drawing2D.AdjustableArrowCap]::new(5, 6)
$script:arrow.CustomEndCap = $script:cap
$script:format = [Drawing.StringFormat]::new()
$script:format.Alignment = [Drawing.StringAlignment]::Center
$script:format.LineAlignment = [Drawing.StringAlignment]::Center
function Start-Canvas($width, $height, $heading) {
    $script:bitmap = [Drawing.Bitmap]::new($width, $height)
    $script:g = [Drawing.Graphics]::FromImage($script:bitmap)
    $script:g.SmoothingMode = [Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $script:g.TextRenderingHint = [Drawing.Text.TextRenderingHint]::AntiAliasGridFit
    $script:g.Clear([Drawing.Color]::White)
    $script:g.DrawString($heading, $script:title, [Drawing.Brushes]::Black,
        [Drawing.RectangleF]::new(30, 20, ($width-60), 70), $script:format)
}
function Box($x,$y,$w,$h,$text) {
    $script:g.FillRectangle([Drawing.Brushes]::WhiteSmoke, $x,$y,$w,$h)
    $script:g.DrawRectangle($script:pen, $x,$y,$w,$h)
    $script:g.DrawString($text, $script:font, [Drawing.Brushes]::Black,
        [Drawing.RectangleF]::new(($x+10),($y+6),($w-20),($h-12)), $script:format)
}
function Arrow($x1,$y1,$x2,$y2) { $script:g.DrawLine($script:arrow,$x1,$y1,$x2,$y2) }
function Label($x,$y,$w,$text) {
    $script:g.DrawString($text, $script:small, [Drawing.Brushes]::Black,
        [Drawing.RectangleF]::new($x,$y,$w,65), $script:format)
}
function Save-Canvas($name) {
    $script:bitmap.Save((Join-Path $PSScriptRoot $name), [Drawing.Imaging.ImageFormat]::Png)
    $script:g.Dispose(); $script:bitmap.Dispose()
}
Start-Canvas 1800 1130 'Архитектура бота-планировщика'
Box 650 120 500 90 "main.py`nВход в программу"
Box 650 280 500 110 "application.py`nСборка компонентов и запуск"
Box 70 280 440 110 "config.py`nПути и загрузка конфигурации"
Box 650 480 500 110 "bot_handlers.py`nКоманды и переходы диалогов"
Box 70 480 440 110 "bot_states.py`nСостояния FSM"
Box 1290 480 440 110 "validators.py, duration.py`nПроверки и разбор ввода"
Box 650 700 500 110 "lesson_service.py`nПравила работы с расписанием"
Box 650 920 500 110 "sqlite_storage.py`nТранзакции и резервные копии"
Box 1290 920 440 110 "SQLite`nБаза занятий и её копии"
Arrow 900 210 900 280
Arrow 510 335 650 335
Arrow 900 390 900 480
Arrow 510 535 650 535
Arrow 1290 535 1150 535
Arrow 900 590 900 700
Label 930 610 300 'Вызовы сервиса'
Arrow 900 810 900 920
Arrow 1150 975 1290 975
Box 70 700 440 110 "storage_middleware.py`nСообщения об ошибках"
$script:g.DrawLine($script:pen,510,755,580,755)
$script:g.DrawLine($script:pen,580,755,580,560)
Arrow 580 560 650 560
Label 70 1030 500 'Сервис и хранилище не зависят от Telegram'
Save-Canvas 'Архитектура бота.png'

Start-Canvas 1800 1450 'Состояния диалогов бота'
Box 670 130 460 85 'Нет активного диалога'
Box 670 290 460 80 'student — имя ученика'
Box 670 440 460 80 'subject — предмет'
Box 670 590 460 80 'date — дата занятия'
Box 670 740 460 80 'time — время начала'
Box 670 890 460 80 'duration — длительность'
Box 1260 890 460 100 "confirm_overlap`nПодтверждение пересечения"
Box 670 1210 460 100 "Запись сохранена`nСостояние очищено"
Arrow 900 215 900 290; Label 940 215 180 '/add'
Arrow 900 370 900 440
Arrow 900 520 900 590
Arrow 900 670 900 740
Arrow 900 820 900 890
Arrow 900 970 900 1210; Label 920 1010 270 'Нет пересечений'
Arrow 1130 940 1260 940; Label 1130 865 130 'Есть'
Arrow 1490 990 1490 1255
Arrow 1490 1255 1130 1255; Label 1500 1080 170 'Да'
$script:g.DrawLine($script:pen,1490,890,1490,630)
Arrow 1490 630 1130 630; Label 1510 700 160 'Нет'
Box 70 290 450 100 "/day`nViewSchedule.date"
Box 70 530 450 100 "Показ расписания`nСостояние очищено"
Arrow 670 175 295 175
Arrow 295 175 295 290
Arrow 295 390 295 530
Box 70 850 450 100 "/cancel`nCancelLesson.lesson_id"
Box 70 1090 450 100 "Отмена занятия`nСостояние очищено"
Arrow 295 950 295 1090
$script:g.DrawLine($script:pen,40,175,295,175)
$script:g.DrawLine($script:pen,40,175,40,900)
Arrow 40 900 70 900
Label 35 665 530 'Если /day вызвана при отмене, после просмотра снова ожидается номер занятия.'
Label 40 1220 540 'Ошибочный ввод оставляет текущий шаг; прошедшее начало возвращает к вводу даты.'
Label 620 1320 1120 'Команда /add начинает ввод заново. /week и /all сохраняют ожидание номера при отмене.'
Save-Canvas 'Состояния диалогов.png'
$script:font.Dispose(); $script:small.Dispose(); $script:title.Dispose()
$script:pen.Dispose(); $script:arrow.Dispose(); $script:cap.Dispose(); $script:format.Dispose()
