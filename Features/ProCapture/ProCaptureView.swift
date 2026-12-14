import SwiftUI
import AVFoundation
import UIKit

struct ProCaptureView: View {
    @StateObject private var model = ProCaptureModel()

    var body: some View {
        ZStack {
            CameraPreview(session: model.session)
                .ignoresSafeArea()

            VStack(spacing: 10) {
                topBar
                if let warning = model.depthWarning {
                    Text(warning)
                        .font(.caption2)
                        .foregroundStyle(.yellow)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 5)
                        .background(.black.opacity(0.5), in: Capsule())
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                Spacer(minLength: 0)
                panel
            }
            .padding(16)
        }
        .onAppear { model.start() }
        .onDisappear { model.stop() }
        .alert("Ошибка камеры", isPresented: errorBinding) {
            Button("OK", role: .cancel) { model.errorText = nil }
        } message: {
            Text(model.errorText ?? "")
        }
    }

    private var errorBinding: Binding<Bool> {
        Binding(
            get: { model.errorText != nil },
            set: { if !$0 { model.errorText = nil } }
        )
    }

    private var topBar: some View {
        HStack {
            Text(model.status)
                .font(.footnote)
                .foregroundStyle(.white)
                .padding(.horizontal, 12)
                .padding(.vertical, 7)
                .background(.black.opacity(0.5), in: Capsule())

            Spacer()

            if model.isCapturing {
                Text("\(model.shotCount)/\(model.burstCount)")
                    .font(.system(.footnote, design: .monospaced).bold())
                    .foregroundStyle(.yellow)
                    .padding(.horizontal, 12)
                    .padding(.vertical, 7)
                    .background(.black.opacity(0.5), in: Capsule())
            }
        }
    }

    private var panel: some View {
        VStack(spacing: 12) {
            settings
            actionButtons
        }
        .padding(14)
        .background(.black.opacity(0.55), in: RoundedRectangle(cornerRadius: 18))
        .tint(.white)
    }

    /// Настройки заперты на время серии: смена ISO/выдержки пересчитывает
    /// диапазоны активного формата, и часть кадров уходит с другим экспонированием —
    /// для фотограмметрии это как разные камеры.
    private var settings: some View {
        VStack(spacing: 12) {
            // Считаем поворот телефона, а не стола: на вращающемся столе
            // телефон неподвижен и секторы не растут. Поэтому «обход в руке».
            Toggle("Обход объекта в руке", isOn: $model.turntableMode)
                .tint(.green)
                .onChange(of: model.turntableMode) { _, _ in model.turntableDidChange() }

            if model.turntableMode {
                HStack(spacing: 8) {
                    Text(model.coverageText)
                        .font(.system(.caption, design: .monospaced))
                        .foregroundStyle(.white.opacity(0.85))
                    Spacer(minLength: 0)
                    Text("\(Int(model.yawDegrees.rounded()))° · сектор \(model.currentSector + 1)/\(model.sectorsTotal)")
                        .font(.caption)
                        .foregroundStyle(.yellow)
                }
                Stepper("Секторов: \(model.sectorCount)", value: $model.sectorCount, in: 8...72, step: 4)
                    .font(.caption)
            }

            Toggle("Ручная экспозиция", isOn: $model.manualExposure)
                // Панель задаёт .tint(.white) для слайдеров, и включённый
                // переключатель становился белой капсулой без видимого состояния.
                .tint(.green)
                .onChange(of: model.manualExposure) { _, _ in model.applySettings() }

            if model.manualExposure {
                HStack {
                    Text("ISO")
                        .font(.caption)
                        .foregroundStyle(.white.opacity(0.7))
                        .frame(width: 34, alignment: .leading)
                    Slider(value: $model.iso, in: model.safeISORange)
                        .onChange(of: model.iso) { _, _ in model.applySettings() }
                    Text("\(Int(model.iso))")
                        .font(.system(.caption, design: .monospaced))
                        .foregroundStyle(.white)
                        .frame(width: 44, alignment: .trailing)
                }

                HStack {
                    Text("Выдержка")
                        .font(.caption)
                        .foregroundStyle(.white.opacity(0.7))
                    Spacer()
                    Menu {
                        ForEach(model.shutterChoices, id: \.self) { value in
                            Button("1/\(Int(value))") {
                                model.shutterDenominator = value
                                model.applySettings()
                            }
                        }
                    } label: {
                        Text("1/\(Int(model.shutterDenominator))")
                            .font(.system(.body, design: .monospaced))
                            .padding(.horizontal, 14)
                            .padding(.vertical, 6)
                            .background(.white.opacity(0.15), in: Capsule())
                            .foregroundStyle(.white)
                    }
                }
            }

            HStack {
                Text("Фокус")
                    .font(.caption)
                    .foregroundStyle(.white.opacity(0.7))
                Spacer()
                Button(model.focusLocked ? "Зафиксирован" : "Автофокус") {
                    model.toggleFocusLock()
                }
                .font(.caption)
                .padding(.horizontal, 14)
                .padding(.vertical, 6)
                .background(model.focusLocked ? .orange.opacity(0.7) : .white.opacity(0.15), in: Capsule())
                .foregroundStyle(.white)
            }

            HStack {
                Text("Кадров")
                    .font(.caption)
                    .foregroundStyle(.white.opacity(0.7))
                Spacer()
                Stepper("\(model.burstCount)", value: $model.burstCount, in: 1...60)
                    .foregroundStyle(.white)
                    .fixedSize()
            }

            HStack {
                Text("Интервал")
                    .font(.caption)
                    .foregroundStyle(.white.opacity(0.7))
                    .frame(width: 70, alignment: .leading)
                Slider(value: $model.burstInterval, in: 0.3...2.0)
                Text(String(format: "%.1f с", model.burstInterval))
                    .font(.system(.caption, design: .monospaced))
                    .foregroundStyle(.white)
                    .frame(width: 48, alignment: .trailing)
            }
        }
        .disabled(model.isCapturing)
    }

    private var actionButtons: some View {
        VStack(spacing: 10) {
            if let archive = model.lastArchive {
                ShareLink(item: archive) {
                    Label("Отдать кадры на ПК", systemImage: "square.and.arrow.up")
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 12)
                        .background(.blue.opacity(0.85), in: RoundedRectangle(cornerRadius: 14))
                        .foregroundStyle(.white)
                }
            }

            Button {
                model.startBurst()
            } label: {
                Label(model.isCapturing ? "Снимаю…" : "Снять серию",
                      systemImage: "camera.fill")
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 16)
                    .background(model.isReady && !model.isCapturing ? .red.opacity(0.85) : .gray.opacity(0.4),
                                in: RoundedRectangle(cornerRadius: 16))
                    .foregroundStyle(.white)
            }
            .disabled(!model.isReady || model.isCapturing)

            // Серию нужно уметь прервать руками: раньше единственным способом
            // остановить 60 кадров был уход с вкладки, и кадры терялись.
            if model.isCapturing {
                Button(role: .destructive) {
                    // stop() гасит сессию и дописывает метаданные, start()
                    // возвращает камеру, чтобы можно было снимать дальше.
                    model.stop()
                    model.start()
                } label: {
                    Label("Остановить", systemImage: "stop.circle")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .tint(.red)
            }
        }
    }
}

struct CameraPreview: UIViewRepresentable {
    let session: AVCaptureSession

    func makeUIView(context: Context) -> PreviewView {
        let view = PreviewView()
        view.previewLayer.session = session
        view.previewLayer.videoGravity = .resizeAspectFill
        applyRotation(to: view)
        return view
    }

    func updateUIView(_ uiView: PreviewView, context: Context) {
        // Соединение превью появляется только после добавления входа в сессию,
        // поэтому поворот проверяем и здесь, а не один раз в makeUIView.
        applyRotation(to: uiView)
    }

    /// Портрет: сенсор смотрит боком, без поворота превью лежит на боку.
    private func applyRotation(to view: PreviewView) {
        guard let connection = view.previewLayer.connection,
              connection.videoRotationAngle != 90,
              connection.isVideoRotationAngleSupported(90) else { return }
        connection.videoRotationAngle = 90
    }
}

final class PreviewView: UIView {
    override class var layerClass: AnyClass { AVCaptureVideoPreviewLayer.self }

    var previewLayer: AVCaptureVideoPreviewLayer {
        guard let layer = layer as? AVCaptureVideoPreviewLayer else {
            fatalError("layer is not AVCaptureVideoPreviewLayer")
        }
        return layer
    }
}
