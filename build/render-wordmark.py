#!/usr/bin/python3
"""Render the release wordmark as a transparent, HiDPI boot asset."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QFont,QFontMetrics,QImage,QPainter,QColor
from PyQt5.QtWidgets import QApplication

app=QApplication([])
font=QFont('DejaVu Sans',40,QFont.Medium)
font.setPixelSize(78)
metrics=QFontMetrics(font)
image=QImage(metrics.horizontalAdvance('SolarOS+')+32,112,QImage.Format_ARGB32_Premultiplied)
image.fill(Qt.transparent)
painter=QPainter(image)
painter.setRenderHint(QPainter.Antialiasing)
painter.setRenderHint(QPainter.TextAntialiasing)
painter.setFont(font);painter.setPen(QColor('#edf2fa'))
painter.drawText(image.rect(),Qt.AlignCenter,'SolarOS+')
painter.end()
output=Path(__file__).resolve().parents[1]/'rootfs/usr/share/plymouth/themes/originos/wordmark.png'
if not image.save(str(output)):raise RuntimeError('Wordmark export failed')
output.chmod(0o644)
print('Rendered',image.width(),image.height(),'SolarOS+ boot wordmark')
