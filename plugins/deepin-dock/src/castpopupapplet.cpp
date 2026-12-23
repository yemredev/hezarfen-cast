// SPDX-License-Identifier: GPL-3.0-or-later
#include "castpopupapplet.h"
#include "i18n.h"

#include <DGuiApplicationHelper>
#include <DFontSizeManager>

#include <QHBoxLayout>
#include <QFrame>
#include <QPainter>
#include <QPainterPath>
#include <QMouseEvent>
#include <QFontMetrics>
#include <QClipboard>
#include <QGuiApplication>
#include <QDesktopServices>
#include <QUrl>
#include <QProcess>
#include <QFileInfo>
#include <QDBusConnection>
#include <QDBusConnectionInterface>
#include <QDBusInterface>
#include <QDBusArgument>
#include <QDBusPendingCall>
#include <QDBusPendingCallWatcher>

DGUI_USE_NAMESPACE
DWIDGET_USE_NAMESPACE
using HezarfenI18n::trEn;

static const QString kService = QStringLiteral("org.hezarfen.Cast1");
static const QString kPath = QStringLiteral("/org/hezarfen/Cast1");
static const QString kInterface = QStringLiteral("org.hezarfen.Cast1");

namespace {

// Custom interactive card for each TV / receiver device.
// Clicking ANYWHERE on the card (or the right pill) triggers connection/disconnection,
// and shows a smooth rotating spinner + "Bağlanıyor..." when connecting.
class DeviceRowCard : public QWidget
{
public:
    DeviceRowCard(const QString &deviceId,
                  const QString &title,
                  const QString &subtitle,
                  bool isCasting,
                  bool isConnecting,
                  int spinnerAngle,
                  std::function<void()> onActivated,
                  QWidget *parent = nullptr)
        : QWidget(parent)
        , m_deviceId(deviceId)
        , m_title(title)
        , m_subtitle(subtitle)
        , m_isCasting(isCasting)
        , m_isConnecting(isConnecting)
        , m_spinnerAngle(spinnerAngle)
        , m_onActivated(std::move(onActivated))
    {
        setFixedHeight(54);
        setMinimumWidth(260);
        setMaximumWidth(298);
        setCursor(Qt::PointingHandCursor);
        setMouseTracking(true);
    }

    void setSpinnerAngle(int angle)
    {
        m_spinnerAngle = angle;
        if (m_isConnecting) {
            update();
        }
    }

protected:
    void paintEvent(QPaintEvent *event) override
    {
        Q_UNUSED(event)
        QPainter p(this);
        p.setRenderHints(QPainter::Antialiasing | QPainter::TextAntialiasing);

        const bool isDark = (DGuiApplicationHelper::instance()->themeType() == DGuiApplicationHelper::DarkType);
        const QColor accentBlue(0, 129, 255);
        const QColor activeGreen(46, 204, 113);
        const QColor dangerRed(231, 76, 60);

        // Card background
        QColor bgCol;
        if (m_isConnecting) {
            bgCol = isDark ? QColor(0, 129, 255, m_hovered ? 58 : 42)
                           : QColor(0, 129, 255, m_hovered ? 38 : 26);
        } else if (m_isCasting) {
            bgCol = isDark ? QColor(46, 204, 113, m_hovered ? 52 : 36)
                           : QColor(46, 204, 113, m_hovered ? 36 : 24);
        } else if (m_pressed) {
            bgCol = isDark ? QColor(255, 255, 255, 38) : QColor(0, 0, 0, 26);
        } else if (m_hovered) {
            bgCol = isDark ? QColor(255, 255, 255, 28) : QColor(0, 0, 0, 18);
        } else {
            bgCol = isDark ? QColor(255, 255, 255, 18) : QColor(0, 0, 0, 11);
        }

        const QRectF cardRect = QRectF(rect()).adjusted(0.5, 0.5, -0.5, -0.5);
        p.setPen((m_isConnecting || m_isCasting)
                     ? QPen(m_isConnecting ? QColor(0, 129, 255, 120) : QColor(46, 204, 113, 120), 1.0)
                     : Qt::NoPen);
        p.setBrush(bgCol);
        p.drawRoundedRect(cardRect, 10.0, 10.0);

        // 1. Left circular TV icon (32x32 at x=10, y=11)
        const QRectF iconCircle(10.0, 11.0, 32.0, 32.0);
        p.setPen(Qt::NoPen);
        if (m_isConnecting) {
            p.setBrush(accentBlue);
        } else if (m_isCasting) {
            p.setBrush(activeGreen);
        } else {
            p.setBrush(isDark ? QColor(255, 255, 255, 24) : QColor(0, 0, 0, 16));
        }
        p.drawEllipse(iconCircle);

        const QColor fgColor = isDark ? QColor(245, 247, 250) : QColor(25, 28, 34);
        const QColor subColor = isDark ? QColor(245, 247, 250, 165) : QColor(25, 28, 34, 155);

        // Draw crisp TV cast icon inside left iconCircle
        const QColor ic = (m_isCasting || m_isConnecting) ? QColor(255, 255, 255) : fgColor;
        p.setPen(QPen(ic, 1.5, Qt::SolidLine, Qt::RoundCap, Qt::RoundJoin));
        p.setBrush(Qt::NoBrush);
        const QRectF tvRect(18.0, 20.0, 16.0, 11.0);
        p.drawRoundedRect(tvRect, 2.0, 2.0);
        p.drawLine(QPointF(22.0, 33.5), QPointF(30.0, 33.5));

        // 2. Right Status Indicator (no "Bağlan" button; rotating spinner on right when clicked!)
        const QRectF rightIndicatorRect(width() - 36.0, (height() - 22.0) / 2.0, 22.0, 22.0);
        if (m_isConnecting) {
            // Smooth rotating circular spinner on the right side
            p.setBrush(Qt::NoBrush);
            p.setPen(QPen(isDark ? QColor(255, 255, 255, 45) : QColor(0, 0, 0, 35), 2.5, Qt::SolidLine, Qt::RoundCap));
            p.drawEllipse(rightIndicatorRect);

            p.setPen(QPen(accentBlue, 2.6, Qt::SolidLine, Qt::RoundCap));
            p.drawArc(rightIndicatorRect, -m_spinnerAngle * 16, 250 * 16);
        } else if (m_isCasting) {
            p.setPen(Qt::NoPen);
            p.setBrush(m_hovered ? dangerRed : activeGreen);
            p.drawEllipse(rightIndicatorRect);
            p.setPen(QPen(Qt::white, 1.8, Qt::SolidLine, Qt::RoundCap, Qt::RoundJoin));
            if (m_hovered) {
                // Stop square on hover
                p.setBrush(Qt::white);
                p.setPen(Qt::NoPen);
                p.drawRoundedRect(rightIndicatorRect.adjusted(6.5, 6.5, -6.5, -6.5), 1.5, 1.5);
            } else {
                // Connected checkmark
                const qreal cx = rightIndicatorRect.center().x();
                const qreal cy = rightIndicatorRect.center().y();
                p.drawLine(QPointF(cx - 4.5, cy + 0.2), QPointF(cx - 1.2, cy + 3.5));
                p.drawLine(QPointF(cx - 1.2, cy + 3.5), QPointF(cx + 4.8, cy - 3.2));
            }
        } else if (m_hovered) {
            // Subtle native chevron on hover
            p.setBrush(Qt::NoBrush);
            p.setPen(QPen(subColor, 1.6, Qt::SolidLine, Qt::RoundCap, Qt::RoundJoin));
            const qreal cx = rightIndicatorRect.center().x() + 2.0;
            const qreal cy = rightIndicatorRect.center().y();
            p.drawLine(QPointF(cx - 2.5, cy - 4.5), QPointF(cx + 2.0, cy));
            p.drawLine(QPointF(cx + 2.0, cy), QPointF(cx - 2.5, cy + 4.5));
        }

        // 3. Center Title & Status Subtitle (full width without bulky button)
        const int textLeft = 50;
        const int rightReserve = (m_isConnecting || m_isCasting) ? 44 : (m_hovered ? 32 : 16);
        const int textWidth = qMax(100, width() - textLeft - rightReserve);

        QFont titleFont = DFontSizeManager::instance()->t8();
        titleFont.setWeight(QFont::DemiBold);
        p.setFont(titleFont);
        p.setPen(fgColor);
        QFontMetrics fmTitle(titleFont);
        p.drawText(QRect(textLeft, 8, textWidth, 20),
                   Qt::AlignLeft | Qt::AlignVCenter,
                   fmTitle.elidedText(m_title, Qt::ElideRight, textWidth));

        QFont subFont = DFontSizeManager::instance()->t9();
        p.setFont(subFont);
        QString subDisplay = m_subtitle;
        if (m_isConnecting) {
            p.setPen(accentBlue);
            subDisplay = trEn("Onay bekleniyor... TV ekranından izin verin",
                              "Waiting for approval... Allow on TV screen");
        } else if (m_isCasting) {
            p.setPen(activeGreen);
            subDisplay = trEn("Onaylandı • Canlı Yayın Aktif",
                              "Approved • Live Stream Active");
        } else {
            p.setPen(subColor);
        }
        QFontMetrics fmSub(subFont);
        p.drawText(QRect(textLeft, 27, textWidth, 18),
                   Qt::AlignLeft | Qt::AlignVCenter,
                   fmSub.elidedText(subDisplay, Qt::ElideRight, textWidth));
    }

    void enterEvent(QEnterEvent *event) override
    {
        m_hovered = true;
        update();
        QWidget::enterEvent(event);
    }

    void leaveEvent(QEvent *event) override
    {
        m_hovered = false;
        m_pressed = false;
        update();
        QWidget::leaveEvent(event);
    }

    void mousePressEvent(QMouseEvent *event) override
    {
        if (event->button() == Qt::LeftButton) {
            m_pressed = true;
            update();
            if (m_onActivated) {
                m_onActivated();
            }
            event->accept();
            return;
        }
        QWidget::mousePressEvent(event);
    }

    void mouseReleaseEvent(QMouseEvent *event) override
    {
        if (event->button() == Qt::LeftButton) {
            m_pressed = false;
            update();
            event->accept();
            return;
        }
        QWidget::mouseReleaseEvent(event);
    }

private:
    QString m_deviceId;
    QString m_title;
    QString m_subtitle;
    bool m_isCasting = false;
    bool m_isConnecting = false;
    bool m_hovered = false;
    bool m_pressed = false;
    int m_spinnerAngle = 0;
    std::function<void()> m_onActivated;
};

// Interactive visual dual-screen mode selector (Windows Win+P / macOS Display style):
// Left card:  [ 1 = 1 ]  Ekranı Yansıt (Aynı görüntü)
// Right card: [ 1 | 2 ]  2. Ekran Yap (Bağımsız ek ekran)
class DualDisplayModeSelector : public QWidget
{
public:
    DualDisplayModeSelector(std::function<void(bool)> onModeSelected, QWidget *parent = nullptr)
        : QWidget(parent)
        , m_onModeSelected(std::move(onModeSelected))
    {
        setFixedHeight(64);
        setCursor(Qt::PointingHandCursor);
        setMouseTracking(true);
    }

    void setExtendMode(bool extend, const QString &targetSummary = QString())
    {
        if (m_isExtend != extend || m_targetSummary != targetSummary) {
            m_isExtend = extend;
            m_targetSummary = targetSummary;
            update();
        }
    }

    bool isExtendMode() const { return m_isExtend; }

protected:
    void paintEvent(QPaintEvent *event) override
    {
        Q_UNUSED(event)
        QPainter p(this);
        p.setRenderHints(QPainter::Antialiasing | QPainter::TextAntialiasing);

        const bool isDark = (DGuiApplicationHelper::instance()->themeType() == DGuiApplicationHelper::DarkType);
        const QColor accentBlue(0, 129, 255);
        const QColor fgColor = isDark ? QColor(245, 247, 250) : QColor(25, 28, 34);
        const QColor subColor = isDark ? QColor(245, 247, 250, 165) : QColor(25, 28, 34, 155);

        const qreal gap = 8.0;
        const qreal cardW = (width() - gap) / 2.0;
        const QRectF leftRect(0.5, 0.5, cardW - 1.0, height() - 1.0);
        const QRectF rightRect(cardW + gap + 0.5, 0.5, cardW - 1.0, height() - 1.0);

        auto drawModeCard = [&](const QRectF &r, bool active, bool hovered, bool isExtendCard) {
            QColor bg;
            if (active) {
                bg = isDark ? QColor(0, 129, 255, 58) : QColor(0, 129, 255, 34);
            } else if (hovered) {
                bg = isDark ? QColor(255, 255, 255, 28) : QColor(0, 0, 0, 18);
            } else {
                bg = isDark ? QColor(255, 255, 255, 16) : QColor(0, 0, 0, 10);
            }
            p.setPen(active ? QPen(accentBlue, 1.5) : QPen(isDark ? QColor(255, 255, 255, 22) : QColor(0, 0, 0, 18), 1.0));
            p.setBrush(bg);
            p.drawRoundedRect(r, 9.0, 9.0);

            // Draw mini dual-monitor graphic at top of card
            const qreal cy = r.top() + 21.0;
            const qreal cx = r.center().x();

            QFont numFont = DFontSizeManager::instance()->t10();
            numFont.setWeight(QFont::Bold);
            p.setFont(numFont);

            if (!isExtendCard) {
                // Mirror icon: two screens both showing "1"
                const QRectF mon1(cx - 26.0, cy - 10.0, 22.0, 15.0);
                const QRectF mon2(cx + 4.0, cy - 10.0, 22.0, 15.0);
                p.setPen(QPen(active ? accentBlue : subColor, 1.4));
                p.setBrush(active ? QColor(0, 129, 255, 45) : Qt::NoBrush);
                p.drawRoundedRect(mon1, 2.5, 2.5);
                p.drawRoundedRect(mon2, 2.5, 2.5);
                p.setPen(active ? fgColor : subColor);
                p.drawText(mon1, Qt::AlignCenter, QStringLiteral("1"));
                p.drawText(mon2, Qt::AlignCenter, QStringLiteral("1"));
                // Equal sign between them
                p.drawText(QRectF(cx - 4.0, cy - 10.0, 8.0, 15.0), Qt::AlignCenter, QStringLiteral("="));
            } else {
                // Extend (2. Ekran) icon: Screen "1" + Screen "2" side by side
                const QRectF mon1(cx - 27.0, cy - 10.0, 22.0, 15.0);
                const QRectF mon2(cx + 5.0, cy - 10.0, 22.0, 15.0);
                p.setPen(QPen(active ? fgColor : subColor, 1.3));
                p.setBrush(Qt::NoBrush);
                p.drawRoundedRect(mon1, 2.5, 2.5);
                p.drawText(mon1, Qt::AlignCenter, QStringLiteral("1"));

                // Highlight 2nd screen
                p.setPen(QPen(active ? accentBlue : subColor, 1.5));
                p.setBrush(active ? accentBlue : QColor(0, 129, 255, 35));
                p.drawRoundedRect(mon2, 2.5, 2.5);
                p.setPen(active ? Qt::white : fgColor);
                p.drawText(mon2, Qt::AlignCenter, QStringLiteral("2"));

                // Plus / arrow between 1 and 2
                p.setPen(active ? accentBlue : subColor);
                p.drawText(QRectF(cx - 5.0, cy - 10.0, 10.0, 15.0), Qt::AlignCenter, QStringLiteral("›"));
            }

            // Card Title & Subtitle
            QFont titleFont = DFontSizeManager::instance()->t9();
            titleFont.setWeight(QFont::DemiBold);
            p.setFont(titleFont);
            p.setPen(active ? (isDark ? Qt::white : QColor(0, 102, 214)) : fgColor);
            p.drawText(QRectF(r.left() + 4, r.top() + 31, r.width() - 8, 16),
                       Qt::AlignCenter,
                       isExtendCard ? trEn("2. Ekran (Uzat)", "Extend (2nd Screen)")
                                    : trEn("Ekranı Yansıt", "Mirror Screen"));

            QFont subFont = DFontSizeManager::instance()->t10();
            p.setFont(subFont);
            p.setPen(subColor);
            p.drawText(QRectF(r.left() + 4, r.top() + 46, r.width() - 8, 14),
                       Qt::AlignCenter,
                       isExtendCard ? trEn("TV bağımsız 2. ekran olur", "Use TV as 2nd display")
                                    : trEn("Ana ekranı birebir kopyalar", "Duplicate main display"));
        };

        drawModeCard(leftRect, !m_isExtend, m_hoverSide == 0, false);
        drawModeCard(rightRect, m_isExtend, m_hoverSide == 1, true);
    }

    void mouseMoveEvent(QMouseEvent *event) override
    {
        const int side = (event->position().x() > width() / 2.0) ? 1 : 0;
        if (side != m_hoverSide) {
            m_hoverSide = side;
            update();
        }
        QWidget::mouseMoveEvent(event);
    }

    void leaveEvent(QEvent *event) override
    {
        m_hoverSide = -1;
        update();
        QWidget::leaveEvent(event);
    }

    void mousePressEvent(QMouseEvent *event) override
    {
        if (event->button() == Qt::LeftButton) {
            const bool pickExtend = (event->position().x() > width() / 2.0);
            if (m_onModeSelected) {
                m_onModeSelected(pickExtend);
            }
            event->accept();
            return;
        }
        QWidget::mousePressEvent(event);
    }

private:
    bool m_isExtend = false;
    int m_hoverSide = -1;
    QString m_targetSummary;
    std::function<void(bool)> m_onModeSelected;
};

// Minimal, cute vector scan button:
// When idle: sleek blue pill with "Tara" / "Scan".
// When scanning: soft rounded badge with a crisp, smooth-rotating minimal circular arc + center pulse dot.
class MinimalScanButton : public QPushButton
{
public:
    explicit MinimalScanButton(const QString &label, QWidget *parent = nullptr)
        : QPushButton(label, parent)
    {
        setCursor(Qt::PointingHandCursor);
        setFixedSize(58, 28);
    }

    void setScanningState(bool scanning, int angle)
    {
        m_scanning = scanning;
        m_angle = angle;
        update();
    }

protected:
    void paintEvent(QPaintEvent *event) override
    {
        Q_UNUSED(event)
        QPainter p(this);
        p.setRenderHints(QPainter::Antialiasing | QPainter::TextAntialiasing);

        const bool isDark = (DGuiApplicationHelper::instance()->themeType() == DGuiApplicationHelper::DarkType);
        const QColor accentBlue(0, 129, 255);
        const QRectF r = QRectF(rect()).adjusted(0.5, 0.5, -0.5, -0.5);

        if (!m_scanning) {
            p.setPen(Qt::NoPen);
            p.setBrush(underMouse() ? QColor(26, 143, 255) : accentBlue);
            p.drawRoundedRect(r, 7.0, 7.0);

            QFont f = DFontSizeManager::instance()->t8();
            f.setWeight(QFont::DemiBold);
            p.setFont(f);
            p.setPen(Qt::white);
            p.drawText(r, Qt::AlignCenter, text());
            return;
        }

        // Cute minimal scanning state: soft glowing pill + smooth rotating ring
        p.setPen(QPen(QColor(0, 129, 255, isDark ? 95 : 75), 1.0));
        p.setBrush(isDark ? QColor(0, 129, 255, 38) : QColor(0, 129, 255, 22));
        p.drawRoundedRect(r, 7.0, 7.0);

        const qreal cx = r.center().x();
        const qreal cy = r.center().y();
        const QRectF ringRect(cx - 7.5, cy - 7.5, 15.0, 15.0);

        // Soft background track ring
        p.setBrush(Qt::NoBrush);
        p.setPen(QPen(isDark ? QColor(255, 255, 255, 38) : QColor(0, 0, 0, 28), 1.8, Qt::SolidLine, Qt::RoundCap));
        p.drawEllipse(ringRect);

        // Smooth rotating primary arc (220 deg)
        p.setPen(QPen(accentBlue, 2.0, Qt::SolidLine, Qt::RoundCap));
        p.drawArc(ringRect, -m_angle * 16, 220 * 16);

        // Tiny center radar dot
        p.setPen(Qt::NoPen);
        p.setBrush(accentBlue);
        p.drawEllipse(QPointF(cx, cy), 1.7, 1.7);
    }

private:
    bool m_scanning = false;
    int m_angle = 0;
};

} // namespace

static QVariantMap extractMapFromArg(const QVariant &v)
{
    if (v.canConvert<QVariantMap>()) {
        return v.toMap();
    }
    if (v.canConvert<QDBusArgument>()) {
        const QDBusArgument arg = v.value<QDBusArgument>();
        QVariantMap map;
        arg >> map;
        return map;
    }
    return {};
}

static QList<QVariantMap> extractMapListFromMessage(const QDBusMessage &reply)
{
    QList<QVariantMap> result;
    if (reply.type() != QDBusMessage::ReplyMessage || reply.arguments().isEmpty()) {
        return result;
    }
    const QVariant first = reply.arguments().at(0);
    if (first.canConvert<QDBusArgument>()) {
        const QDBusArgument arg = first.value<QDBusArgument>();
        if (arg.currentType() == QDBusArgument::ArrayType) {
            arg.beginArray();
            while (!arg.atEnd()) {
                QVariant elem = arg.asVariant();
                QVariantMap m = extractMapFromArg(elem);
                if (!m.isEmpty()) {
                    result.append(m);
                }
            }
            arg.endArray();
        }
    }
    return result;
}

CastPopupApplet::CastPopupApplet(QWidget *parent)
    : QWidget(parent)
    , m_encoderName(QStringLiteral("WebRTC GPU H.264"))
    , m_streamUrl(QStringLiteral("http://127.0.0.1:8989"))
{
    // Match SubPluginPage width (330px) for 1:1 Wayland surface & mouse coordinate mapping
    setFixedSize(330, 520);
    setAttribute(Qt::WA_TranslucentBackground);

    m_engines = {
        {QStringLiteral("auto"), trEn("Otomatik (En İyi Motor)", "Auto (Best Engine)")},
        {QStringLiteral("webos"), trEn("LG webOS (WebRTC GPU H.264)", "LG webOS (WebRTC GPU H.264)")},
        {QStringLiteral("miracast"), trEn("Miracast Wi-Fi Direct (P2P)", "Miracast Wi-Fi Direct (P2P)")},
        {QStringLiteral("chromecast"), trEn("Android TV / Chromecast", "Android TV / Chromecast")},
        {QStringLiteral("dlna"), trEn("DLNA / UPnP MediaRenderer", "DLNA / UPnP MediaRenderer")},
        {QStringLiteral("tizen"), trEn("Samsung Tizen SmartView", "Samsung Tizen SmartView")},
        {QStringLiteral("airplay"), trEn("Apple TV / AirPlay (HLS)", "Apple TV / AirPlay (HLS)")},
        {QStringLiteral("webreceiver"), trEn("Web Alıcı (WebRTC / MSE)", "Web Receiver (WebRTC / MSE)")}
    };

    m_qualities = {
        {QStringLiteral("1080p60"), trEn("1080p 60 FPS (GPU H.264)", "1080p 60 FPS (GPU H.264)")},
        {QStringLiteral("1080p30"), trEn("1080p 30 FPS (Dengeli)", "1080p 30 FPS (Balanced)")},
        {QStringLiteral("720p60"), trEn("720p 60 FPS (Hafif Ağ)", "720p 60 FPS (Light LAN)")}
    };

    m_manualProtos = {
        {QStringLiteral("auto"), trEn("Otomatik", "Auto")},
        {QStringLiteral("webos"), QStringLiteral("LG webOS")},
        {QStringLiteral("tizen"), QStringLiteral("Samsung")},
        {QStringLiteral("chromecast"), QStringLiteral("Android TV")},
        {QStringLiteral("airplay"), QStringLiteral("Apple TV")},
        {QStringLiteral("dlna"), QStringLiteral("DLNA")},
        {QStringLiteral("miracast"), QStringLiteral("Miracast")}
    };

    setupUi();
    applyThemeStyle();

    connect(DGuiApplicationHelper::instance(), &DGuiApplicationHelper::themeTypeChanged,
            this, &CastPopupApplet::applyThemeStyle);

    QDBusConnection::sessionBus().connect(
        kService, kPath, kInterface, QStringLiteral("StateChanged"),
        this, SLOT(onDBusStateChanged(QDBusMessage)));

    QDBusConnection::sessionBus().connect(
        kService, kPath, kInterface, QStringLiteral("DevicesChanged"),
        this, SLOT(onDBusDevicesChanged(QDBusMessage)));

    m_spinnerTimer = new QTimer(this);
    m_spinnerTimer->setInterval(45);
    connect(m_spinnerTimer, &QTimer::timeout, this, &CastPopupApplet::onSpinnerTick);

    m_pollTimer = new QTimer(this);
    m_pollTimer->setInterval(5000);
    connect(m_pollTimer, &QTimer::timeout, this, &CastPopupApplet::fetchState);
    m_pollTimer->start();

    QTimer::singleShot(150, this, &CastPopupApplet::refreshAll);
}

void CastPopupApplet::updateEmbedMinHeight(int minHeight)
{
    const int targetH = qBound(480, minHeight, 580);
    setFixedSize(330, targetH);
    update();
}

void CastPopupApplet::setupUi()
{
    auto *rootLayout = new QVBoxLayout(this);
    rootLayout->setContentsMargins(14, 6, 16, 10);
    rootLayout->setSpacing(7);

    // 1. Status Card
    auto *statusFrame = new QFrame(this);
    statusFrame->setObjectName(QStringLiteral("cardFrame"));
    statusFrame->setFixedHeight(54);
    statusFrame->setSizePolicy(QSizePolicy::Expanding, QSizePolicy::Fixed);
    auto *statusLayout = new QHBoxLayout(statusFrame);
    statusLayout->setContentsMargins(10, 8, 12, 8);
    statusLayout->setSpacing(8);

    auto *statusTextLayout = new QVBoxLayout();
    statusTextLayout->setSpacing(2);
    m_statusTitleLabel = new QLabel(trEn("Ekran Yansıtma Hazır", "Screen Mirroring Ready"), statusFrame);
    m_statusTitleLabel->setTextFormat(Qt::PlainText);
    QFont boldFont = DFontSizeManager::instance()->t6();
    boldFont.setWeight(QFont::DemiBold);
    m_statusTitleLabel->setFont(boldFont);

    m_statusSubLabel = new QLabel(m_encoderName, statusFrame);
    m_statusSubLabel->setTextFormat(Qt::PlainText);
    m_statusSubLabel->setFont(DFontSizeManager::instance()->t9());
    m_statusSubLabel->setObjectName(QStringLiteral("subLabel"));

    statusTextLayout->addWidget(m_statusTitleLabel);
    statusTextLayout->addWidget(m_statusSubLabel);
    statusLayout->addLayout(statusTextLayout, 1);

    m_scanButton = new MinimalScanButton(trEn("Tara", "Scan"), statusFrame);
    connect(m_scanButton, &QPushButton::clicked, this, &CastPopupApplet::triggerScan);

    m_stopButton = new QPushButton(trEn("Durdur", "Stop"), statusFrame);
    m_stopButton->setObjectName(QStringLiteral("dangerBtn"));
    m_stopButton->setCursor(Qt::PointingHandCursor);
    m_stopButton->setFixedSize(64, 28);
    m_stopButton->hide();
    connect(m_stopButton, &QPushButton::clicked, this, &CastPopupApplet::stopCasting);

    statusLayout->addWidget(m_scanButton);
    statusLayout->addWidget(m_stopButton);
    rootLayout->addWidget(statusFrame);

    // 1b. Compact Escalating Update Banner (hidden until update_available is true)
    m_updateBanner = new QFrame(this);
    m_updateBanner->setObjectName(QStringLiteral("cardFrame"));
    auto *updLayout = new QHBoxLayout(m_updateBanner);
    updLayout->setContentsMargins(10, 6, 10, 6);
    updLayout->setSpacing(6);
    m_updateLabel = new QLabel(m_updateBanner);
    m_updateLabel->setTextFormat(Qt::PlainText);
    m_updateLabel->setFont(DFontSizeManager::instance()->t9());
    m_updateNowBtn = new QPushButton(trEn("Güncelle", "Update"), m_updateBanner);
    m_updateNowBtn->setObjectName(QStringLiteral("primaryBtn"));
    m_updateNowBtn->setCursor(Qt::PointingHandCursor);
    m_updateNowBtn->setFixedHeight(24);
    connect(m_updateNowBtn, &QPushButton::clicked, this, [this]() {
        if (m_updateNowBtn->property("openRelease").toBool()) {
            const QString url = m_updateUrl.isEmpty()
                                    ? QStringLiteral("https://github.com/yemredev/hezarfen-cast/releases")
                                    : m_updateUrl;
            if (url.startsWith(QStringLiteral("https://github.com/yemredev/hezarfen-cast/releases/")) ||
                url.startsWith(QStringLiteral("https://github.com/jigerdev/hezarfen-cast/releases/")) ||
                url == QStringLiteral("https://github.com/yemredev/hezarfen-cast/releases")) {
                QDesktopServices::openUrl(QUrl(url));
            }
            m_updateBanner->hide();
            return;
        }
        m_updateNowBtn->setEnabled(false);
        m_updateLabel->setText(trEn("Güncelleme başlatılıyor...", "Starting update..."));
        QDBusMessage call = QDBusMessage::createMethodCall(
            kService, kPath, kInterface, QStringLiteral("InstallUpdate"));
        QDBusConnection::sessionBus().asyncCall(call);
    });
    m_updateLaterBtn = new QPushButton(trEn("Daha Sonra", "Later"), m_updateBanner);
    m_updateLaterBtn->setObjectName(QStringLiteral("selectorBtn"));
    m_updateLaterBtn->setCursor(Qt::PointingHandCursor);
    m_updateLaterBtn->setFixedHeight(24);
    connect(m_updateLaterBtn, &QPushButton::clicked, this, [this]() {
        m_updateBanner->hide();
        QDBusMessage call = QDBusMessage::createMethodCall(
            kService, kPath, kInterface, QStringLiteral("DismissUpdateReminder"));
        QDBusConnection::sessionBus().asyncCall(call);
    });
    updLayout->addWidget(m_updateLabel, 1);
    updLayout->addWidget(m_updateNowBtn);
    updLayout->addWidget(m_updateLaterBtn);
    m_updateBanner->hide();
    rootLayout->addWidget(m_updateBanner);

    // 2. Clean Visual Dual-Display Mode & Target Card (Windows Win+P / macOS Display style)
    auto *configFrame = new QFrame(this);
    configFrame->setObjectName(QStringLiteral("cardFrame"));
    configFrame->setSizePolicy(QSizePolicy::Expanding, QSizePolicy::Maximum);
    auto *configLayout = new QVBoxLayout(configFrame);
    configLayout->setContentsMargins(10, 8, 10, 8);
    configLayout->setSpacing(7);

    auto *dualSelector = new DualDisplayModeSelector([this](bool pickExtend) {
        if (!pickExtend) {
            for (int i = 0; i < m_monitors.size(); ++i) {
                const QString mid = m_monitors[i].value(QStringLiteral("id")).toString();
                if (!mid.startsWith(QStringLiteral("extend")) && !mid.startsWith(QStringLiteral("win-"))) {
                    m_monitorIndex = i;
                    break;
                }
            }
        } else {
            int foundIdx = -1;
            for (int i = 0; i < m_monitors.size(); ++i) {
                const QString mid = m_monitors[i].value(QStringLiteral("id")).toString();
                if (mid == QStringLiteral("extend-ws2") || mid.startsWith(QStringLiteral("extend"))) {
                    foundIdx = i;
                    break;
                }
            }
            if (foundIdx >= 0) {
                m_monitorIndex = foundIdx;
            }
        }
        if (!m_openInlineMenu.isEmpty()) {
            m_openInlineMenu.clear();
            if (m_inlineMenuContainer) m_inlineMenuContainer->hide();
        }
        updateConfigButtonsText();
        sendConfigToDaemon();
    }, configFrame);
    m_visualDisplayPreview = dualSelector;
    configLayout->addWidget(dualSelector);

    // Single context-aware row: "Ekran:" (when mirroring) or "2. Ekran:" (when extending)
    auto *targetRow = new QHBoxLayout();
    targetRow->setSpacing(6);
    m_targetRowLabel = new QLabel(trEn("Ekran:", "Screen:"), configFrame);
    m_targetRowLabel->setFont(DFontSizeManager::instance()->t8());
    m_targetRowLabel->setFixedWidth(62);

    m_monitorButton = new QPushButton(configFrame);
    m_monitorButton->setObjectName(QStringLiteral("selectorBtn"));
    m_monitorButton->setCursor(Qt::PointingHandCursor);
    m_monitorButton->setFont(DFontSizeManager::instance()->t8());
    m_monitorButton->setFixedHeight(28);
    connect(m_monitorButton, &QPushButton::clicked, this, &CastPopupApplet::onCycleMonitorClicked);

    targetRow->addWidget(m_targetRowLabel);
    targetRow->addWidget(m_monitorButton, 1);
    configLayout->addLayout(targetRow);

    // Compact Quality + Engine selector row
    auto *qeRow = new QHBoxLayout();
    qeRow->setSpacing(6);

    m_qualityButton = new QPushButton(configFrame);
    m_qualityButton->setObjectName(QStringLiteral("selectorBtn"));
    m_qualityButton->setCursor(Qt::PointingHandCursor);
    m_qualityButton->setFont(DFontSizeManager::instance()->t9());
    m_qualityButton->setFixedHeight(26);
    connect(m_qualityButton, &QPushButton::clicked, this, &CastPopupApplet::onCycleQualityClicked);

    m_engineButton = new QPushButton(configFrame);
    m_engineButton->setObjectName(QStringLiteral("selectorBtn"));
    m_engineButton->setCursor(Qt::PointingHandCursor);
    m_engineButton->setFont(DFontSizeManager::instance()->t9());
    m_engineButton->setFixedHeight(26);
    connect(m_engineButton, &QPushButton::clicked, this, &CastPopupApplet::onCycleEngineClicked);

    qeRow->addWidget(m_qualityButton, 1);
    qeRow->addWidget(m_engineButton, 1);
    configLayout->addLayout(qeRow);

    m_inlineMenuContainer = new QWidget(configFrame);
    m_inlineMenuContainer->setObjectName(QStringLiteral("inlineMenuBox"));
    m_inlineMenuContainer->setSizePolicy(QSizePolicy::Expanding, QSizePolicy::Maximum);
    m_inlineMenuLayout = new QVBoxLayout(m_inlineMenuContainer);
    m_inlineMenuLayout->setContentsMargins(4, 4, 4, 4);
    m_inlineMenuLayout->setSpacing(2);
    m_inlineMenuContainer->hide();
    configLayout->addWidget(m_inlineMenuContainer);

    m_audioCheck = new QCheckBox(trEn("Sistem Sesini TV'ye Aktar", "Stream System Audio to TV"), configFrame);
    m_audioCheck->setFont(DFontSizeManager::instance()->t8());
    m_audioCheck->setCursor(Qt::PointingHandCursor);
    m_audioCheck->setChecked(true);
    connect(m_audioCheck, &QCheckBox::toggled, this, &CastPopupApplet::onAudioToggled);
    configLayout->addWidget(m_audioCheck);

    rootLayout->addWidget(configFrame);

    // 3. Discovered Devices List Header & ScrollArea
    m_devicesHeaderLabel = new QLabel(trEn("TV ve Alıcı Cihazlar • Tıklayarak Bağlanın", "TVs & Receivers • Click to Connect"), this);
    QFont secFont = DFontSizeManager::instance()->t8();
    secFont.setWeight(QFont::DemiBold);
    m_devicesHeaderLabel->setFont(secFont);
    m_devicesHeaderLabel->setSizePolicy(QSizePolicy::Expanding, QSizePolicy::Fixed);
    rootLayout->addWidget(m_devicesHeaderLabel);

    m_scrollArea = new QScrollArea(this);
    m_scrollArea->setWidgetResizable(true);
    m_scrollArea->setFrameShape(QFrame::NoFrame);
    m_scrollArea->setHorizontalScrollBarPolicy(Qt::ScrollBarAlwaysOff);
    m_scrollArea->setMinimumHeight(40);
    m_scrollArea->viewport()->setAttribute(Qt::WA_TranslucentBackground);

    m_deviceListContainer = new QWidget(m_scrollArea);
    m_deviceListContainer->setAttribute(Qt::WA_TranslucentBackground);
    m_deviceListContainer->setObjectName(QStringLiteral("transparentContainer"));
    m_deviceListLayout = new QVBoxLayout(m_deviceListContainer);
    m_deviceListLayout->setContentsMargins(0, 0, 2, 0);
    m_deviceListLayout->setSpacing(6);
    m_deviceListLayout->setAlignment(Qt::AlignTop);

    m_scrollArea->setWidget(m_deviceListContainer);
    rootLayout->addWidget(m_scrollArea, 1);

    // 4. Collapsible "Gelişmiş Seçenekler" Toggle + Hidden Manual TV IP & Web Receiver Card
    auto *advHeaderRow = new QHBoxLayout();
    advHeaderRow->setContentsMargins(0, 0, 0, 0);
    m_advancedToggleBtn = new QPushButton(trEn("Gelişmiş Seçenekler ▾", "Advanced Options ▾"), this);
    m_advancedToggleBtn->setObjectName(QStringLiteral("advToggleBtn"));
    m_advancedToggleBtn->setCursor(Qt::PointingHandCursor);
    m_advancedToggleBtn->setFont(DFontSizeManager::instance()->t9());
    m_advancedToggleBtn->setFixedHeight(22);
    advHeaderRow->addStretch(1);
    advHeaderRow->addWidget(m_advancedToggleBtn);
    advHeaderRow->addStretch(1);
    rootLayout->addLayout(advHeaderRow);

    auto *manualFrame = new QFrame(this);
    manualFrame->setObjectName(QStringLiteral("cardFrame"));
    m_manualFrame = manualFrame;
    auto *manualLayout = new QVBoxLayout(manualFrame);
    manualLayout->setContentsMargins(8, 6, 10, 6);
    manualLayout->setSpacing(5);

    auto *ipRow = new QHBoxLayout();
    ipRow->setSpacing(4);
    m_manualIpEdit = new QLineEdit(manualFrame);
    m_manualIpEdit->setPlaceholderText(trEn("TV IP (örn. 192.168.1.50)", "TV IP (e.g. 192.168.1.50)"));
    m_manualIpEdit->setFont(DFontSizeManager::instance()->t9());

    m_manualProtoButton = new QPushButton(trEn("Otomatik ⟳", "Auto ⟳"), manualFrame);
    m_manualProtoButton->setObjectName(QStringLiteral("smallBtn"));
    m_manualProtoButton->setCursor(Qt::PointingHandCursor);
    m_manualProtoButton->setFont(DFontSizeManager::instance()->t9());
    m_manualProtoButton->setFixedHeight(24);
    connect(m_manualProtoButton, &QPushButton::clicked, this, [this]() {
        m_manualProtoIndex = (m_manualProtoIndex + 1) % m_manualProtos.size();
        m_manualProtoButton->setText(m_manualProtos[m_manualProtoIndex].second + QStringLiteral(" ⟳"));
    });

    m_addDeviceButton = new QPushButton(trEn("Ekle", "Add"), manualFrame);
    m_addDeviceButton->setObjectName(QStringLiteral("actionBtn"));
    m_addDeviceButton->setCursor(Qt::PointingHandCursor);
    m_addDeviceButton->setFixedSize(50, 24);
    connect(m_addDeviceButton, &QPushButton::clicked, this, &CastPopupApplet::onAddManualDeviceClicked);

    ipRow->addWidget(m_manualIpEdit, 1);
    ipRow->addWidget(m_manualProtoButton);
    ipRow->addWidget(m_addDeviceButton);
    manualLayout->addLayout(ipRow);

    auto *webRow = new QHBoxLayout();
    webRow->setSpacing(4);
    m_webUrlLabel = new QLabel(trEn("TV Tarayıcı: http://127.0.0.1:8989", "TV Browser: http://127.0.0.1:8989"), manualFrame);
    m_webUrlLabel->setFont(DFontSizeManager::instance()->t9());
    m_webUrlLabel->setObjectName(QStringLiteral("subLabel"));

    m_copyUrlButton = new QPushButton(trEn("Kopyala", "Copy"), manualFrame);
    m_copyUrlButton->setObjectName(QStringLiteral("smallBtn"));
    m_copyUrlButton->setCursor(Qt::PointingHandCursor);
    m_copyUrlButton->setFixedHeight(22);
    connect(m_copyUrlButton, &QPushButton::clicked, this, &CastPopupApplet::onCopyUrlClicked);

    m_openWebButton = new QPushButton(trEn("Aç", "Open"), manualFrame);
    m_openWebButton->setObjectName(QStringLiteral("smallBtn"));
    m_openWebButton->setCursor(Qt::PointingHandCursor);
    m_openWebButton->setFixedHeight(22);
    connect(m_openWebButton, &QPushButton::clicked, this, &CastPopupApplet::openWebReceiver);

    webRow->addWidget(m_webUrlLabel, 1);
    webRow->addWidget(m_copyUrlButton);
    webRow->addWidget(m_openWebButton);
    manualLayout->addLayout(webRow);

    manualFrame->hide();
    rootLayout->addWidget(manualFrame);

    connect(m_advancedToggleBtn, &QPushButton::clicked, this, [this]() {
        const bool showAdv = !m_manualFrame->isVisible();
        m_manualFrame->setVisible(showAdv);
        m_advancedToggleBtn->setText(showAdv
                                         ? trEn("Gelişmiş Seçenekler ▴", "Advanced Options ▴")
                                         : trEn("Gelişmiş Seçenekler ▾", "Advanced Options ▾"));
    });

    updateConfigButtonsText();
}

void CastPopupApplet::applyThemeStyle()
{
    const bool isDark = (DGuiApplicationHelper::instance()->themeType() == DGuiApplicationHelper::DarkType);
    const QString cardBg = isDark ? QStringLiteral("rgba(255, 255, 255, 0.08)")
                                  : QStringLiteral("rgba(0, 0, 0, 0.05)");
    const QString textCol = isDark ? QStringLiteral("#f5f7fa") : QStringLiteral("#191c22");
    const QString subCol = isDark ? QStringLiteral("rgba(245, 247, 250, 0.65)")
                                 : QStringLiteral("rgba(25, 28, 34, 0.65)");
    const QString btnBg = isDark ? QStringLiteral("rgba(255, 255, 255, 0.13)")
                                 : QStringLiteral("rgba(0, 0, 0, 0.08)");
    const QString btnHover = isDark ? QStringLiteral("rgba(255, 255, 255, 0.22)")
                                    : QStringLiteral("rgba(0, 0, 0, 0.14)");

    setStyleSheet(QStringLiteral(
        "QWidget { color: %1; }"
        "QFrame#cardFrame { background: %2; border-radius: 10px; }"
        "QWidget#transparentContainer, QScrollArea { background: transparent; }"
        "QLabel#subLabel { color: %3; }"
        "QPushButton#actionBtn { background: #0081ff; color: white; border: none; border-radius: 6px; padding: 3px 8px; font-weight: 600; }"
        "QPushButton#actionBtn:hover { background: #1a8fff; }"
        "QPushButton#dangerBtn { background: #e74c3c; color: white; border: none; border-radius: 6px; padding: 3px 8px; font-weight: 600; }"
        "QPushButton#dangerBtn:hover { background: #ff5e4d; }"
        "QPushButton#selectorBtn { background: %4; border: none; border-radius: 6px; padding: 2px 8px; text-align: left; }"
        "QPushButton#selectorBtn:hover { background: %5; }"
        "QWidget#inlineMenuBox { background: %4; border-radius: 7px; }"
        "QPushButton#menuOptBtn { background: transparent; border: none; border-radius: 5px; padding: 3px 8px; text-align: left; }"
        "QPushButton#menuOptBtn:hover { background: #0081ff; color: white; }"
        "QPushButton#smallBtn { background: %4; border: none; border-radius: 5px; padding: 2px 7px; }"
        "QPushButton#smallBtn:hover { background: #0081ff; color: white; }"
        "QPushButton#advToggleBtn { background: transparent; color: %3; border: none; border-radius: 5px; padding: 2px 10px; }"
        "QPushButton#advToggleBtn:hover { background: %4; color: %1; }"
        "QLineEdit { background: %4; border: none; border-radius: 6px; padding: 3px 6px; }"
    ).arg(textCol, cardBg, subCol, btnBg, btnHover));
}

void CastPopupApplet::updateConfigButtonsText()
{
    if (m_scanButton) m_scanButton->setText(trEn("Tara", "Scan"));
    if (m_audioCheck) m_audioCheck->setText(trEn("Sistem Sesini TV'ye Aktar", "Stream System Audio to TV"));
    if (m_advancedToggleBtn && m_manualFrame) {
        m_advancedToggleBtn->setText(m_manualFrame->isVisible()
                                         ? trEn("Gelişmiş Seçenekler ▴", "Advanced Options ▴")
                                         : trEn("Gelişmiş Seçenekler ▾", "Advanced Options ▾"));
    }
    if (m_addDeviceButton) m_addDeviceButton->setText(trEn("Ekle", "Add"));
    if (m_openWebButton) m_openWebButton->setText(trEn("Aç", "Open"));
    if (m_manualIpEdit) m_manualIpEdit->setPlaceholderText(trEn("TV IP (örn. 192.168.1.50)", "TV IP (e.g. 192.168.1.50)"));

    if (m_qualityButton && m_qualityIndex >= 0 && m_qualityIndex < m_qualities.size()) {
        const QString qShort = m_qualities[m_qualityIndex].first.toUpper();
        const QString qArrow = (m_openInlineMenu == QStringLiteral("quality")) ? QStringLiteral(" ▴") : QStringLiteral(" ▾");
        m_qualityButton->setText(trEn("Kalite: ", "Quality: ") + qShort + qArrow);
    }
    if (m_engineButton && m_engineIndex >= 0 && m_engineIndex < m_engines.size()) {
        const QString eId = m_engines[m_engineIndex].first;
        const QString eShort = (eId == QStringLiteral("auto"))
                                   ? trEn("Otomatik", "Auto")
                                   : eId.toUpper();
        const QString eArrow = (m_openInlineMenu == QStringLiteral("engine")) ? QStringLiteral(" ▴") : QStringLiteral(" ▾");
        m_engineButton->setText(trEn("Motor: ", "Engine: ") + eShort + eArrow);
    }

    if (m_monitorButton) {
        QString monText = trEn("1. Ana Ekran (1920×1200)", "1. Main Display (1920×1200)");
        QString monId = QStringLiteral("eDP");
        if (!m_monitors.isEmpty() && m_monitorIndex >= 0 && m_monitorIndex < m_monitors.size()) {
            monText = m_monitors[m_monitorIndex].value(QStringLiteral("label")).toString();
            monId = m_monitors[m_monitorIndex].value(QStringLiteral("id")).toString();
        }
        const bool isExtendMode = monId.startsWith(QStringLiteral("extend")) || monId.startsWith(QStringLiteral("win-"));
        if (m_visualDisplayPreview) {
            static_cast<DualDisplayModeSelector *>(m_visualDisplayPreview)->setExtendMode(isExtendMode, monText);
            m_visualDisplayPreview->update();
        }
        if (m_targetRowLabel) {
            m_targetRowLabel->setText(isExtendMode ? trEn("2. Ekran:", "2nd Screen:") : trEn("Ekran:", "Screen:"));
        }
        QFontMetrics fm(m_monitorButton->font());
        const QString arrow = (m_openInlineMenu == QStringLiteral("monitor")) ? QStringLiteral("  ▴") : QStringLiteral("  ▾");
        m_monitorButton->setText(fm.elidedText(monText, Qt::ElideRight, 195) + arrow);
    }
}

void CastPopupApplet::toggleInlineSelectorMenu(const QString &which)
{
    while (QLayoutItem *item = m_inlineMenuLayout->takeAt(0)) {
        if (QWidget *w = item->widget()) {
            w->deleteLater();
        }
        delete item;
    }

    if (m_openInlineMenu == which) {
        m_openInlineMenu.clear();
        m_inlineMenuContainer->hide();
        updateConfigButtonsText();
        return;
    }

    m_openInlineMenu = which;

    auto addOption = [&](const QString &label, bool selected, std::function<void()> onPick) {
        QFont optFont = DFontSizeManager::instance()->t9();
        QFontMetrics fm(optFont);
        const QString fullText = (selected ? QStringLiteral("✓  ") : QStringLiteral("    ")) + label;
        auto *optBtn = new QPushButton(
            fm.elidedText(fullText, Qt::ElideRight, 265),
            m_inlineMenuContainer);
        optBtn->setObjectName(QStringLiteral("menuOptBtn"));
        optBtn->setCursor(Qt::PointingHandCursor);
        optBtn->setFont(optFont);
        optBtn->setFixedHeight(25);
        connect(optBtn, &QPushButton::clicked, this, [this, onPick = std::move(onPick)]() {
            m_openInlineMenu.clear();
            m_inlineMenuContainer->hide();
            onPick();
            updateConfigButtonsText();
        });
        m_inlineMenuLayout->addWidget(optBtn);
    };

    if (which == QStringLiteral("monitor")) {
        QString curId = QStringLiteral("eDP");
        if (!m_monitors.isEmpty() && m_monitorIndex >= 0 && m_monitorIndex < m_monitors.size()) {
            curId = m_monitors[m_monitorIndex].value(QStringLiteral("id")).toString();
        }
        const bool isExtendMode = curId.startsWith(QStringLiteral("extend")) || curId.startsWith(QStringLiteral("win-"));

        int addedCount = 0;
        for (int i = 0; i < m_monitors.size(); ++i) {
            const QString mid = m_monitors[i].value(QStringLiteral("id")).toString();
            const bool itemIsExtend = mid.startsWith(QStringLiteral("extend")) || mid.startsWith(QStringLiteral("win-"));
            // Filter strictly by current mode so Mirror only shows physical monitors and Extend only shows 2nd-screen options!
            if (itemIsExtend != isExtendMode) {
                continue;
            }
            if (addedCount >= 4 && i != m_monitorIndex) {
                continue;
            }
            const QString lbl = m_monitors[i].value(QStringLiteral("label")).toString();
            addOption(lbl, i == m_monitorIndex, [this, i]() {
                m_monitorIndex = i;
                sendConfigToDaemon();
            });
            ++addedCount;
        }
    } else if (which == QStringLiteral("quality")) {
        for (int i = 0; i < m_qualities.size(); ++i) {
            addOption(m_qualities[i].second, i == m_qualityIndex, [this, i]() {
                m_qualityIndex = i;
                sendConfigToDaemon();
            });
        }
    } else if (which == QStringLiteral("engine")) {
        for (int i = 0; i < m_engines.size(); ++i) {
            addOption(m_engines[i].second, i == m_engineIndex, [this, i]() {
                m_engineIndex = i;
                QDBusMessage call = QDBusMessage::createMethodCall(
                    kService, kPath, kInterface, QStringLiteral("SetPreferredEngine"));
                call << m_engines[i].first;
                QDBusConnection::sessionBus().asyncCall(call);
            });
        }
    }

    m_inlineMenuContainer->show();
    updateConfigButtonsText();
}

void CastPopupApplet::onSpinnerTick()
{
    m_spinnerAngle = (m_spinnerAngle + 18) % 360;
    for (int i = 0; i < m_deviceListLayout->count(); ++i) {
        if (auto *card = static_cast<DeviceRowCard *>(m_deviceListLayout->itemAt(i)->widget())) {
            card->setSpinnerAngle(m_spinnerAngle);
        }
    }
    if (m_scanButton) {
        static_cast<MinimalScanButton *>(m_scanButton)->setScanningState(m_isScanning, m_spinnerAngle);
    }
    updateTopStatusUi();
}

void CastPopupApplet::updateTopStatusUi()
{
    if (m_scanButton) {
        static_cast<MinimalScanButton *>(m_scanButton)->setScanningState(m_isScanning, m_spinnerAngle);
    }

    if (!m_connectingDeviceId.isEmpty()) {
        const QString devTitle = m_connectingDeviceName.isEmpty()
                                     ? trEn("Akıllı TV", "Smart TV")
                                     : m_connectingDeviceName;
        QFontMetrics fm(m_statusTitleLabel->font());
        m_statusTitleLabel->setText(fm.elidedText(
            trEn("Bağlanıyor: %1", "Connecting: %1").arg(devTitle), Qt::ElideRight, 210));
        m_statusSubLabel->setText(trEn("Görüntü ve ses akışı TV'ye bağlanıyor...", "Connecting video and audio stream to TV..."));
        m_scanButton->hide();
        m_stopButton->show();
        m_stopButton->setText(trEn("İptal", "Cancel"));
        return;
    }

    m_scanButton->show();
    m_stopButton->setText(trEn("Durdur", "Stop"));

    if (m_isCasting) {
        QFontMetrics fm(m_statusTitleLabel->font());
        m_statusTitleLabel->setText(fm.elidedText(
            trEn("Yayında: %1", "Casting: %1").arg(
                m_activeDeviceName.isEmpty() ? trEn("Akıllı TV", "Smart TV") : m_activeDeviceName),
            Qt::ElideRight, 155));
        const QString subInfo = m_vdisplayInfo.isEmpty()
                                    ? trEn("Bağlandı • %1", "Connected • %1").arg(m_streamUrl)
                                    : QStringLiteral("%1 • %2").arg(m_vdisplayInfo, m_streamUrl);
        m_statusSubLabel->setText(subInfo);
        m_stopButton->show();
    } else if (m_isScanning) {
        m_statusTitleLabel->setText(trEn("Cihazlar Taranıyor...", "Scanning Devices..."));
        m_statusSubLabel->setText(trEn("LG, Samsung, Android TV, AirPlay aranıyor...", "Searching LG, Samsung, Android TV, AirPlay..."));
        m_stopButton->hide();
    } else {
        m_statusTitleLabel->setText(trEn("Ekran Yansıtma Hazır", "Screen Mirroring Ready"));
        m_statusSubLabel->setText(m_lastError.isEmpty() ? m_encoderName : m_lastError);
        m_stopButton->hide();
    }
}

void CastPopupApplet::ensureDaemonRunning()
{
    if (auto *busIface = QDBusConnection::sessionBus().interface()) {
        if (busIface->isServiceRegistered(kService)) {
            return;
        }
    }
    QProcess::startDetached(QStringLiteral("/usr/bin/systemctl"),
                            {QStringLiteral("--user"), QStringLiteral("start"), QStringLiteral("hezarfen-daemon.service")});
}

void CastPopupApplet::refreshAll()
{
    ensureDaemonRunning();
    fetchMonitors();
    fetchDevices();
    fetchState();
}

void CastPopupApplet::triggerScan()
{
    ensureDaemonRunning();
    m_isScanning = true;
    if (!m_spinnerTimer->isActive()) {
        m_spinnerTimer->start();
    }
    updateTopStatusUi();
    QDBusMessage call = QDBusMessage::createMethodCall(kService, kPath, kInterface, QStringLiteral("ScanDevices"));
    QDBusConnection::sessionBus().asyncCall(call);
    QTimer::singleShot(2500, this, [this]() {
        m_isScanning = false;
        if (m_connectingDeviceId.isEmpty()) {
            m_spinnerTimer->stop();
        }
        fetchDevices();
        fetchState();
    });
}

void CastPopupApplet::stopCasting()
{
    m_connectingDeviceId.clear();
    m_connectingDeviceName.clear();
    m_spinnerTimer->stop();
    QDBusMessage call = QDBusMessage::createMethodCall(kService, kPath, kInterface, QStringLiteral("StopCast"));
    QDBusConnection::sessionBus().asyncCall(call);
    m_isCasting = false;
    m_activeDeviceId.clear();
    m_activeDeviceName.clear();
    updateTopStatusUi();
    rebuildDeviceListUi(true);
    QTimer::singleShot(400, this, [this]() {
        fetchState();
        fetchDevices();
    });
}

void CastPopupApplet::openWebReceiver()
{
    QDesktopServices::openUrl(QUrl(m_streamUrl));
}

void CastPopupApplet::fetchState()
{
    QDBusMessage call = QDBusMessage::createMethodCall(kService, kPath, kInterface, QStringLiteral("GetState"));
    QDBusPendingCall pending = QDBusConnection::sessionBus().asyncCall(call, 1500);
    auto *watcher = new QDBusPendingCallWatcher(pending, this);
    connect(watcher, &QDBusPendingCallWatcher::finished, this, [this](QDBusPendingCallWatcher *w) {
        QDBusMessage reply = w->reply();
        if (reply.type() == QDBusMessage::ReplyMessage && !reply.arguments().isEmpty()) {
            onDBusStateChanged(reply);
        }
        w->deleteLater();
    });
}

void CastPopupApplet::fetchMonitors()
{
    QDBusMessage call = QDBusMessage::createMethodCall(kService, kPath, kInterface, QStringLiteral("GetMonitors"));
    QDBusPendingCall pending = QDBusConnection::sessionBus().asyncCall(call, 1500);
    auto *watcher = new QDBusPendingCallWatcher(pending, this);
    connect(watcher, &QDBusPendingCallWatcher::finished, this, [this](QDBusPendingCallWatcher *w) {
        const QList<QVariantMap> mons = extractMapListFromMessage(w->reply());
        if (!mons.isEmpty()) {
            QString prevId;
            if (!m_monitors.isEmpty() && m_monitorIndex >= 0 && m_monitorIndex < m_monitors.size()) {
                prevId = m_monitors[m_monitorIndex].value(QStringLiteral("id")).toString();
            }
            m_monitors = mons;
            if (!prevId.isEmpty()) {
                for (int i = 0; i < m_monitors.size(); ++i) {
                    if (m_monitors[i].value(QStringLiteral("id")).toString() == prevId) {
                        m_monitorIndex = i;
                        break;
                    }
                }
            }
            if (m_monitorIndex >= m_monitors.size()) {
                m_monitorIndex = 0;
            }
            updateConfigButtonsText();
        }
        w->deleteLater();
    });
}

void CastPopupApplet::fetchDevices()
{
    QDBusMessage call = QDBusMessage::createMethodCall(kService, kPath, kInterface, QStringLiteral("GetDevices"));
    QDBusPendingCall pending = QDBusConnection::sessionBus().asyncCall(call, 1500);
    auto *watcher = new QDBusPendingCallWatcher(pending, this);
    connect(watcher, &QDBusPendingCallWatcher::finished, this, [this](QDBusPendingCallWatcher *w) {
        const QDBusMessage reply = w->reply();
        if (reply.type() == QDBusMessage::ReplyMessage) {
            m_devices = extractMapListFromMessage(reply);
            rebuildDeviceListUi(false);
        }
        w->deleteLater();
    });
}

void CastPopupApplet::onDBusStateChanged(const QDBusMessage &msg)
{
    if (msg.arguments().isEmpty()) {
        return;
    }
    const QVariantMap st = extractMapFromArg(msg.arguments().at(0));
    if (st.isEmpty()) {
        return;
    }

    const QString status = st.value(QStringLiteral("status")).toString();
    m_isCasting = (status == QStringLiteral("casting"));
    m_activeDeviceId = st.value(QStringLiteral("active_device_id")).toString();
    m_activeDeviceName = st.value(QStringLiteral("active_device_name")).toString();
    m_streamUrl = st.value(QStringLiteral("stream_url"), QStringLiteral("http://127.0.0.1:8989")).toString();
    m_encoderName = st.value(QStringLiteral("encoder"), QStringLiteral("WebRTC GPU H.264")).toString();
    m_lastError = st.value(QStringLiteral("error")).toString();
    m_vdisplayInfo = st.value(QStringLiteral("virtual_display_info")).toString();

    const bool updAvail = st.value(QStringLiteral("update_available"), false).toBool();
    const QString updVer = st.value(QStringLiteral("update_version")).toString();
    const QString updStatus = st.value(QStringLiteral("update_status")).toString();
    const QString updErr = st.value(QStringLiteral("update_error")).toString();
    m_updateUrl = st.value(QStringLiteral("update_url")).toString();
    const int snoozeMin = st.value(QStringLiteral("update_next_snooze_min"), 30).toInt();
    if (m_updateBanner && m_updateLabel && m_updateNowBtn && m_updateLaterBtn) {
        if (updStatus == QStringLiteral("checking") ||
            updStatus == QStringLiteral("downloading") ||
            updStatus == QStringLiteral("verifying") ||
            updStatus == QStringLiteral("installing") ||
            updStatus == QStringLiteral("restarting")) {
            QString stTxt = trEn("Güncelleniyor...", "Updating...");
            if (updStatus == QStringLiteral("downloading")) stTxt = trEn("İndiriliyor: v%1...", "Downloading v%1...").arg(updVer);
            else if (updStatus == QStringLiteral("verifying")) stTxt = trEn("SHA-256 doğrulanıyor...", "Verifying SHA-256...");
            else if (updStatus == QStringLiteral("installing")) stTxt = trEn("Güncelleme kuruluyor...", "Installing update...");
            else if (updStatus == QStringLiteral("restarting")) stTxt = trEn("Servis yeniden başlatılıyor...", "Restarting services...");
            m_updateLabel->setText(stTxt);
            m_updateNowBtn->setEnabled(false);
            m_updateLaterBtn->hide();
            m_updateBanner->show();
        } else if (updStatus == QStringLiteral("error") && !updErr.isEmpty()) {
            m_updateLabel->setText(trEn("Hata: %1", "Error: %1").arg(updErr.left(34)));
            m_updateNowBtn->setProperty("openRelease", true);
            m_updateNowBtn->setText(trEn("İndir", "Open"));
            m_updateNowBtn->setEnabled(true);
            m_updateLaterBtn->setText(snoozeMin >= 60
                                          ? trEn("1 sa sonra", "Later (1h)")
                                          : trEn("30 dk sonra", "Later (30m)"));
            m_updateLaterBtn->show();
            m_updateBanner->show();
        } else if (updAvail && !updVer.isEmpty()) {
            m_updateLabel->setText(trEn("Yeni sürüm: v%1", "New update: v%1").arg(updVer));
            m_updateNowBtn->setProperty("openRelease", false);
            m_updateNowBtn->setText(trEn("Güncelle", "Update"));
            m_updateNowBtn->setEnabled(true);
            m_updateLaterBtn->setText(snoozeMin >= 60
                                          ? trEn("1 sa sonra", "Later (1h)")
                                          : trEn("30 dk sonra", "Later (30m)"));
            m_updateLaterBtn->show();
            m_updateBanner->show();
        } else {
            m_updateBanner->hide();
        }
    }

    if (status == QStringLiteral("connecting") && !m_activeDeviceId.isEmpty()) {
        m_connectingDeviceId = m_activeDeviceId;
        m_connectingDeviceName = m_activeDeviceName;
        if (!m_spinnerTimer->isActive()) {
            m_spinnerTimer->start();
        }
    } else if (status == QStringLiteral("casting") || status == QStringLiteral("idle")) {
        m_connectingDeviceId.clear();
        m_connectingDeviceName.clear();
        if (!m_isScanning) {
            m_spinnerTimer->stop();
        }
    }

    m_webUrlLabel->setText(trEn("TV Tarayıcı: %1", "TV Browser: %1").arg(m_streamUrl));

    m_updatingControls = true;
    const QString selMon = st.value(QStringLiteral("selected_monitor")).toString();
    for (int i = 0; i < m_monitors.size(); ++i) {
        if (m_monitors[i].value(QStringLiteral("id")).toString() == selMon) {
            m_monitorIndex = i;
            break;
        }
    }
    const QString prefEng = st.value(QStringLiteral("preferred_engine"), QStringLiteral("auto")).toString();
    for (int i = 0; i < m_engines.size(); ++i) {
        if (m_engines[i].first == prefEng) {
            m_engineIndex = i;
            break;
        }
    }
    const QString qual = st.value(QStringLiteral("quality")).toString();
    for (int i = 0; i < m_qualities.size(); ++i) {
        if (m_qualities[i].first == qual) {
            m_qualityIndex = i;
            break;
        }
    }
    if (st.contains(QStringLiteral("audio_enabled"))) {
        m_audioCheck->setChecked(st.value(QStringLiteral("audio_enabled")).toBool());
    }
    m_updatingControls = false;

    updateConfigButtonsText();
    updateTopStatusUi();
    rebuildDeviceListUi(false);

    QString tileSubtitle;
    if (!m_connectingDeviceId.isEmpty()) {
        tileSubtitle = trEn("Bağlanıyor: %1", "Connecting: %1").arg(m_connectingDeviceName);
    } else if (m_isCasting) {
        tileSubtitle = m_activeDeviceName.isEmpty() ? trEn("Yayında", "Casting") : m_activeDeviceName;
    } else {
        tileSubtitle = trEn("%1 Alıcı Hazır", "%1 Receiver(s) Ready").arg(qMax(1, int(m_devices.size())));
    }
    const QString tooltip = m_isCasting
                                ? trEn("Ekran Yansıtma: %1", "Screen Mirroring: %1").arg(tileSubtitle)
                                : trEn("Ekran Yansıtma (LG / Samsung / Android / Apple TV)",
                                       "Screen Mirroring (LG / Samsung / Android / Apple TV)");
    emit castingStateChanged(m_isCasting || !m_connectingDeviceId.isEmpty(), tileSubtitle, tooltip);
}

void CastPopupApplet::onDBusDevicesChanged(const QDBusMessage &msg)
{
    Q_UNUSED(msg)
    fetchDevices();
    fetchState();
}

void CastPopupApplet::onCycleMonitorClicked()
{
    if (m_openInlineMenu != QStringLiteral("monitor")) {
        fetchMonitors();
    }
    toggleInlineSelectorMenu(QStringLiteral("monitor"));
}

void CastPopupApplet::onCycleEngineClicked()
{
    toggleInlineSelectorMenu(QStringLiteral("engine"));
}

void CastPopupApplet::onCycleQualityClicked()
{
    toggleInlineSelectorMenu(QStringLiteral("quality"));
}

void CastPopupApplet::onAudioToggled(bool checked)
{
    Q_UNUSED(checked)
    if (!m_updatingControls) {
        sendConfigToDaemon();
    }
}

void CastPopupApplet::sendConfigToDaemon()
{
    QString monitor = QStringLiteral("eDP");
    if (!m_monitors.isEmpty() && m_monitorIndex >= 0 && m_monitorIndex < m_monitors.size()) {
        monitor = m_monitors[m_monitorIndex].value(QStringLiteral("id")).toString();
    }
    const bool audio = m_audioCheck->isChecked();
    const QString quality = m_qualities[m_qualityIndex].first;

    QDBusMessage call = QDBusMessage::createMethodCall(kService, kPath, kInterface, QStringLiteral("SetConfig"));
    call << monitor << audio << quality;
    QDBusConnection::sessionBus().asyncCall(call);
}

void CastPopupApplet::onAddManualDeviceClicked()
{
    const QString ip = m_manualIpEdit->text().trimmed();
    if (ip.isEmpty()) {
        return;
    }
    const QString proto = m_manualProtos[m_manualProtoIndex].first;
    m_manualIpEdit->clear();

    QDBusMessage call = QDBusMessage::createMethodCall(kService, kPath, kInterface, QStringLiteral("AddManualDevice"));
    call << ip << QString() << proto;
    QDBusPendingCall pending = QDBusConnection::sessionBus().asyncCall(call, 3000);
    auto *watcher = new QDBusPendingCallWatcher(pending, this);
    connect(watcher, &QDBusPendingCallWatcher::finished, this, [this, ip](QDBusPendingCallWatcher *w) {
        QDBusMessage reply = w->reply();
        fetchDevices();
        if (reply.type() == QDBusMessage::ReplyMessage && !reply.arguments().isEmpty()) {
            const QString devId = reply.arguments().at(0).toString();
            if (!devId.isEmpty()) {
                startCastToDevice(devId, ip);
            }
        }
        w->deleteLater();
    });
}

void CastPopupApplet::onCopyUrlClicked()
{
    if (QClipboard *cb = QGuiApplication::clipboard()) {
        cb->setText(m_streamUrl);
        m_copyUrlButton->setText(trEn("Kopyalandı", "Copied"));
        QTimer::singleShot(1500, this, [this]() {
            m_copyUrlButton->setText(trEn("Kopyala", "Copy"));
        });
    }
}

void CastPopupApplet::startCastToDevice(const QString &deviceId, const QString &deviceName)
{
    // Enter "Bağlanıyor..." state with right-side rotating spinner;
    // stays in connecting state until the TV approves ("casting") or rejects ("idle").
    m_connectingDeviceId = deviceId;
    m_connectingDeviceName = deviceName;
    m_lastError.clear();
    if (!m_spinnerTimer->isActive()) {
        m_spinnerTimer->start();
    }
    updateTopStatusUi();
    rebuildDeviceListUi(true);

    emit castingStateChanged(true,
                             trEn("Onay Bekleniyor: %1", "Waiting Approval: %1").arg(deviceName),
                             trEn("Ekran Yansıtma Onay Bekleniyor: %1", "Screen Mirroring Waiting Approval: %1").arg(deviceName));

    QDBusMessage call = QDBusMessage::createMethodCall(kService, kPath, kInterface, QStringLiteral("StartCast"));
    call << deviceId;
    QDBusPendingCall pending = QDBusConnection::sessionBus().asyncCall(call, 8000);
    auto *watcher = new QDBusPendingCallWatcher(pending, this);
    connect(watcher, &QDBusPendingCallWatcher::finished, this, [this, deviceId](QDBusPendingCallWatcher *w) {
        const QDBusMessage reply = w->reply();
        bool callFailed = (reply.type() == QDBusMessage::ErrorMessage);
        QString errMsg = reply.errorMessage();
        if (!callFailed && !reply.arguments().isEmpty()) {
            const QVariant firstArg = reply.arguments().at(0);
            if (firstArg.canConvert<QDBusArgument>()) {
                const QDBusArgument arg = firstArg.value<QDBusArgument>();
                if (arg.currentType() == QDBusArgument::StructureType) {
                    bool okVal = true;
                    QString retMsg;
                    arg.beginStructure();
                    arg >> okVal >> retMsg;
                    arg.endStructure();
                    if (!okVal) {
                        callFailed = true;
                        errMsg = retMsg;
                    }
                }
            } else if (firstArg.userType() == QMetaType::Bool && !firstArg.toBool()) {
                callFailed = true;
                if (reply.arguments().size() > 1) {
                    errMsg = reply.arguments().at(1).toString();
                }
            }
        }
        if (callFailed && m_connectingDeviceId == deviceId) {
            m_connectingDeviceId.clear();
            m_connectingDeviceName.clear();
            m_lastError = errMsg.isEmpty() ? trEn("Bağlantı başlatılamadı", "Connection failed to start") : errMsg;
            if (!m_isScanning) {
                m_spinnerTimer->stop();
            }
            updateTopStatusUi();
            rebuildDeviceListUi(true);
        }
        w->deleteLater();
        fetchState();
        fetchDevices();
    });
}

void CastPopupApplet::rebuildDeviceListUi(bool force)
{
    QStringList sigParts;
    sigParts.reserve(m_devices.size() + 2);
    sigParts.append(m_connectingDeviceId);
    sigParts.append(m_activeDeviceId);
    for (const QVariantMap &dev : std::as_const(m_devices)) {
        sigParts.append(QStringLiteral("%1:%2:%3:%4:%5").arg(
            dev.value(QStringLiteral("id")).toString(),
            dev.value(QStringLiteral("state")).toString(),
            dev.value(QStringLiteral("name")).toString(),
            dev.value(QStringLiteral("brand")).toString(),
            dev.value(QStringLiteral("details")).toString()));
    }
    const QString newSig = sigParts.join(QLatin1Char('|'));
    if (!force && newSig == m_lastDevicesSignature) {
        return;
    }
    m_lastDevicesSignature = newSig;

    while (QLayoutItem *item = m_deviceListLayout->takeAt(0)) {
        if (QWidget *w = item->widget()) {
            w->deleteLater();
        }
        delete item;
    }

    m_devicesHeaderLabel->setText(
        trEn("TV ve Alıcı Cihazlar (%1) • Tıklayarak Bağlanın",
             "TVs & Receivers (%1) • Click to Connect").arg(m_devices.size()));

    for (const QVariantMap &dev : std::as_const(m_devices)) {
        const QString id = dev.value(QStringLiteral("id")).toString();
        const QString name = dev.value(QStringLiteral("name")).toString();
        const QString brand = dev.value(QStringLiteral("brand")).toString();
        const QString details = dev.value(QStringLiteral("details")).toString();
        const QString state = dev.value(QStringLiteral("state")).toString();

        const bool isConnecting = (state == QStringLiteral("connecting") || m_connectingDeviceId == id);
        const bool isCurrent = !isConnecting && (state == QStringLiteral("casting") || (m_isCasting && id == m_activeDeviceId));

        const QString baseTitle = (name.startsWith(QLatin1Char('[')) || name.contains(brand, Qt::CaseInsensitive))
                                      ? name
                                      : QStringLiteral("[%1] %2").arg(brand, name);
        const QString displayTitle = baseTitle;

        auto *card = new DeviceRowCard(
            id,
            displayTitle,
            details,
            isCurrent,
            isConnecting,
            m_spinnerAngle,
            [this, id, baseTitle, isCurrent, isConnecting]() {
                if (isCurrent || isConnecting) {
                    stopCasting();
                } else {
                    startCastToDevice(id, baseTitle);
                }
            },
            m_deviceListContainer);

        m_deviceListLayout->addWidget(card);
    }
}
