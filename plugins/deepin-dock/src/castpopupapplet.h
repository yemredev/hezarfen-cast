// SPDX-License-Identifier: GPL-3.0-or-later
#ifndef CASTPOPUPAPPLET_H
#define CASTPOPUPAPPLET_H

#include <QWidget>
#include <QVBoxLayout>
#include <QScrollArea>
#include <QCheckBox>
#include <QLabel>
#include <QPushButton>
#include <QLineEdit>
#include <QTimer>
#include <QVariantMap>
#include <QList>
#include <QPair>
#include <QDBusMessage>

class CastPopupApplet : public QWidget
{
    Q_OBJECT
public:
    explicit CastPopupApplet(QWidget *parent = nullptr);
    ~CastPopupApplet() override = default;

    void refreshAll();
    void triggerScan();
    void stopCasting();
    void openWebReceiver();
    void updateEmbedMinHeight(int minHeight);

signals:
    void castingStateChanged(bool active, const QString &subtitle, const QString &tooltip);
    void appletHeightChanged(int height);

private slots:
    void onDBusStateChanged(const QDBusMessage &msg);
    void onDBusDevicesChanged(const QDBusMessage &msg);
    void onCycleMonitorClicked();
    void onCycleEngineClicked();
    void onCycleQualityClicked();
    void onAudioToggled(bool checked);
    void onAddManualDeviceClicked();
    void onCopyUrlClicked();
    void onSpinnerTick();

private:
    void setupUi();
    void ensureDaemonRunning();
    void fetchState();
    void fetchMonitors();
    void fetchDevices();
    void startCastToDevice(const QString &deviceId, const QString &deviceName);
    void sendConfigToDaemon();
    void rebuildDeviceListUi(bool force = false);
    void updateTopStatusUi();
    void updateConfigButtonsText();
    void toggleInlineSelectorMenu(const QString &which);
    void applyThemeStyle();

    bool m_isCasting = false;
    bool m_isScanning = false;
    bool m_updatingControls = false;
    QString m_connectingDeviceId;
    QString m_connectingDeviceName;
    QString m_activeDeviceId;
    QString m_activeDeviceName;
    QString m_encoderName;
    QString m_lastError;
    QString m_streamUrl;
    QString m_vdisplayInfo;
    QString m_updateUrl;
    QString m_lastDevicesSignature;

    int m_spinnerAngle = 0;
    QTimer *m_spinnerTimer = nullptr;
    QTimer *m_pollTimer = nullptr;

    QList<QVariantMap> m_devices;
    QList<QVariantMap> m_monitors;
    int m_monitorIndex = 0;

    QList<QPair<QString, QString>> m_engines;
    int m_engineIndex = 0;

    QList<QPair<QString, QString>> m_qualities;
    int m_qualityIndex = 0;

    QList<QPair<QString, QString>> m_manualProtos;
    int m_manualProtoIndex = 0;

    QLabel *m_statusTitleLabel = nullptr;
    QLabel *m_statusSubLabel = nullptr;
    QPushButton *m_scanButton = nullptr;
    QPushButton *m_stopButton = nullptr;

    QFrame *m_updateBanner = nullptr;
    QLabel *m_updateLabel = nullptr;
    QPushButton *m_updateNowBtn = nullptr;
    QPushButton *m_updateLaterBtn = nullptr;

    QPushButton *m_modeMirrorButton = nullptr;
    QPushButton *m_modeExtendButton = nullptr;
    QWidget *m_visualDisplayPreview = nullptr;
    QLabel *m_targetRowLabel = nullptr;
    QPushButton *m_monitorButton = nullptr;
    QPushButton *m_engineButton = nullptr;
    QPushButton *m_qualityButton = nullptr;
    QWidget *m_inlineMenuContainer = nullptr;
    QVBoxLayout *m_inlineMenuLayout = nullptr;
    QString m_openInlineMenu;
    QCheckBox *m_audioCheck = nullptr;

    QLabel *m_devicesHeaderLabel = nullptr;
    QScrollArea *m_scrollArea = nullptr;
    QWidget *m_deviceListContainer = nullptr;
    QVBoxLayout *m_deviceListLayout = nullptr;

    QPushButton *m_advancedToggleBtn = nullptr;
    QWidget *m_manualFrame = nullptr;
    QLineEdit *m_manualIpEdit = nullptr;
    QPushButton *m_manualProtoButton = nullptr;
    QPushButton *m_addDeviceButton = nullptr;

    QLabel *m_webUrlLabel = nullptr;
    QPushButton *m_copyUrlButton = nullptr;
    QPushButton *m_openWebButton = nullptr;
};

#endif // CASTPOPUPAPPLET_H
