import Foundation
import ARKit
import RealityKit
import Combine
import simd

@MainActor
final class MeshScanSession: NSObject, ObservableObject {

    @Published var isScanning = false
    @Published var isBusy = false
    @Published var vertexCount = 0
    @Published var faceCount = 0
    @Published var anchorCount = 0
    @Published var status = "Нажмите «Старт» и обойдите объект"
    @Published var lastArchive: URL?
    @Published var errorText: String?
    @Published var rulerPoints: [SIMD3<Float>] = []
    /// Габарит всего отсканированного меша в метрах (world-space AABB).
    @Published var sizeMeters: SIMD3<Float> = .zero
    /// Предупреждение от ARKit о качестве трекинга.
    @Published var trackingWarning: String?
    /// Состояние трекинга словами: попадает в отчёт автопилота, чтобы «меш пуст»
    /// можно было отличить от «камера смотрела в однотонную стену».
    @Published var trackingStateText: String = "неизвестно"
    /// Габарит по осям предмета (умный), например 100.2 × 60.1 × 40.3 мм.
    @Published var smartSize: SIMD3<Float>?
    /// "TABLE" — считали от плоскости стола, "OBB" — по осям предмета, nil — не удалось.
    @Published var smartMethod: String?
    @Published var smartBusy = false
    /// Почему «умный» габарит не получился: причина, а не молчание.
    @Published var smartHint: String?

    /// Известная длина эталона, мм — её вводит пользователь.
    @Published private(set) var calibrationKnownMM: Double?
    /// Что показала линейка на этой же длине, мм.
    @Published private(set) var calibrationMeasuredMM: Double?
    /// Поправка, на которую умножается меш при экспорте (1 — без калибровки).
    @Published private(set) var calibrationFactor: Double = 1

    /// Расстояние между двумя поставленными точками, метры.
    var rulerDistance: Float? {
        guard rulerPoints.count == 2 else { return nil }
        return simd_distance(rulerPoints[0], rulerPoints[1])
    }

    private(set) var anchors: [UUID: ARMeshAnchor] = [:]
    weak var arView: ARView?
    private var lastRecount = Date.distantPast
    /// Сессия стоит на паузе, но уже что-то накоплено — можно продолжать без сброса.
    private var isPaused = false
    /// Поколение работы: увеличивается на reset()/start(), чтобы поздние задачи
    /// экспорта не писали результат в уже новую сессию.
    private var generation = 0

    /// Кэш локального AABB якоря: пока число вершин не изменилось, вершины не перечитываем.
    private struct AnchorBox {
        var count: Int
        var lo: SIMD3<Float>
        var hi: SIMD3<Float>
    }
    private var anchorBoxes: [UUID: AnchorBox] = [:]

    func attach(_ view: ARView) {
        arView = view
        view.session.delegate = self
    }

    // MARK: - Управление

    func start() {
        guard ARWorldTrackingConfiguration.isSupported else {
            errorText = "ARKit не поддерживается на этом устройстве"
            return
        }

        let configuration = ARWorldTrackingConfiguration()

        guard ARWorldTrackingConfiguration.supportsSceneReconstruction(.meshWithClassification)
                || ARWorldTrackingConfiguration.supportsSceneReconstruction(.mesh) else {
            errorText = "LiDAR-реконструкция недоступна"
            return
        }

        if ARWorldTrackingConfiguration.supportsSceneReconstruction(.meshWithClassification) {
            configuration.sceneReconstruction = .meshWithClassification
        } else {
            configuration.sceneReconstruction = .mesh
        }

        configuration.planeDetection = [.horizontal, .vertical]
        configuration.environmentTexturing = .automatic

        if ARWorldTrackingConfiguration.supportsFrameSemantics(.sceneDepth) {
            configuration.frameSemantics.insert(.sceneDepth)
        }

        anchors.removeAll()
        vertexCount = 0
        faceCount = 0
        anchorCount = 0
        errorText = nil
        rulerPoints.removeAll()  // точки старой мировой системы после сброса трекинга недействительны
        generation &+= 1

        arView?.session.run(configuration, options: [.resetTracking, .removeExistingAnchors])
        isScanning = true
        isPaused = false
        status = "Сканирование: ведите телефоном медленно, 0.3–2 м"
    }

    /// Продолжение после «Пауза»: та же система координат, накопленный меш живёт.
    /// Раньше единственной кнопкой был start(), а он делает resetTracking и стирает
    /// anchors — то есть продолжения не существовало, хотя статус его обещал.
    func resume() {
        guard isPaused, let arView else {
            start()
            return
        }
        let configuration = ARWorldTrackingConfiguration()
        if ARWorldTrackingConfiguration.supportsSceneReconstruction(.meshWithClassification) {
            configuration.sceneReconstruction = .meshWithClassification
        } else {
            configuration.sceneReconstruction = .mesh
        }
        configuration.planeDetection = [.horizontal, .vertical]
        configuration.environmentTexturing = .automatic
        if ARWorldTrackingConfiguration.supportsFrameSemantics(.sceneDepth) {
            configuration.frameSemantics.insert(.sceneDepth)
        }
        arView.session.run(configuration, options: [])
        isScanning = true
        isPaused = false
        status = "Продолжаю: ведите телефоном медленно, 0.3–2 м"
    }

    func stop() {
        let wasScanning = isScanning
        arView?.session.pause()
        isScanning = false
        isPaused = !anchors.isEmpty
        guard wasScanning else {
            // stop() зовут и с onDisappear, и при уходе с вкладки: если съёмка не шла,
            // подсказку не трогаем, иначе на свежем экране «Старт» живёт рядом с «Пауза».
            if !isPaused { status = "Нажмите «Старт» и обойдите объект" }
            return
        }
        status = isPaused ? "Пауза. Можно продолжить или экспортировать" : "Пауза"
    }

    func reset() {
        generation &+= 1
        arView?.session.pause()
        anchors.removeAll()
        anchorBoxes.removeAll()
        vertexCount = 0
        faceCount = 0
        anchorCount = 0
        sizeMeters = .zero
        smartSize = nil
        smartMethod = nil
        smartHint = nil
        smartBusy = false
        trackingWarning = nil
        isScanning = false
        isPaused = false
        isBusy = false
        errorText = nil
        lastArchive = nil
        rulerPoints.removeAll()
        calibrationKnownMM = nil
        calibrationMeasuredMM = nil
        calibrationFactor = 1
        status = "Сброшено"
    }

    // MARK: - Линейка

    /// Тап по экрану: ставит точку A и B, третьим тапом начинает заново.
    func addRulerPoint(at tap: CGPoint, in viewSize: CGSize) {
        guard let frame = arView?.session.currentFrame else {
            status = "Кадр AR ещё не готов — подождите секунду"
            return
        }

        guard let point = RulerPicker.worldPoint(tap: tap, viewSize: viewSize, frame: frame) else {
            status = "В этой точке нет глубины — наведите на поверхность объекта"
            return
        }

        if rulerPoints.count >= 2 {
            rulerPoints.removeAll()
        }
        rulerPoints.append(point)

        if let distance = rulerDistance {
            status = String(format: "Расстояние: %.1f мм", distance * 1000)
        } else {
            status = "Точка A есть, тапните точку B"
        }
    }

    func clearRuler() {
        rulerPoints.removeAll()
        status = "Линейка сброшена"
    }

    // MARK: - Калибровка по эталону

    /// Пользователь тапнул две точки на эталоне известной длины и ввёл эту длину.
    /// Считаем поправку: LiDAR ошибается систематически на 1–3 %, и эта поправка
    /// переносится на весь меш при экспорте.
    func calibrate(withKnownMM knownMM: Double) {
        guard knownMM > 0 else {
            status = "Введите известную длину эталона в миллиметрах"
            return
        }
        guard let distance = rulerDistance, distance > 0.005 else {
            status = "Сначала тапните две точки на эталоне"
            return
        }

        let measuredMM = Double(distance) * 1000
        let factor = knownMM / measuredMM

        // Допуск тот же порядок, что у автокалибровки по эталону (ReferenceRect):
        // LiDAR ошибается на единицы процентов, поэтому поправка больше ±2× —
        // это не «эталон снят неточно», а промах двумя тапами по 2–3 см.
        guard factor.isFinite, factor > 0.5, factor < 2.0 else {
            status = String(
                format: "Замер %.0f мм против %.0f мм — поправка ×%.2f слишком велика. "
                    + "Проверьте, что тапнули два конца эталона, а не соседние точки.",
                measuredMM, knownMM, factor
            )
            return
        }

        calibrationKnownMM = knownMM
        calibrationMeasuredMM = measuredMM
        calibrationFactor = factor
        status = String(
            format: "Калибровка: эталон %.1f мм, замер %.1f мм, поправка %+.2f %%",
            knownMM, measuredMM, (factor - 1) * 100
        )
    }

    /// Калибровка по предмету известного размера прямо в кадре: прямоугольник
    /// находит Vision, стороны считаются по LiDAR-глубине его углов. Ручная
    /// линейка остаётся на случай, когда эталона под рукой нет.
    func calibrate(withReference kind: ReferenceKind) {
        let frame = arView?.session.currentFrame
        status = "Ищу «\(kind.title)» в кадре…"

        switch ReferenceScanner.detect(kind: kind, frame: frame) {
        case .failure(let failure):
            status = failure.message
        case .success(let detection):
            let measuredMM = Double(detection.measuredMM)
            let factor = Double(detection.factor)
            calibrationKnownMM = Double(detection.nominalMM)
            calibrationMeasuredMM = measuredMM
            calibrationFactor = factor
            status = String(
                format: "Эталон %@: замер %.1f мм против %.1f мм, поправка %+.2f %%",
                kind.title, measuredMM, Double(detection.nominalMM), (factor - 1) * 100
            )
        }
    }

    func clearCalibration() {
        calibrationKnownMM = nil
        calibrationMeasuredMM = nil
        calibrationFactor = 1
        status = "Калибровка сброшена: экспорт в «сырых» метрах LiDAR"
    }

    // MARK: - Умный габарит

    /// Габарит по осям предмета, а не по осям мира.
    /// Тяжелее, чем AABB (десятки тысяч граней), поэтому не на каждом кадре.
    func computeSmartBox() {
        guard !anchors.isEmpty else {
            status = "Меш пуст: сначала просканируйте объект"
            return
        }
        guard !smartBusy else { return }
        smartBusy = true
        status = "Считаю габарит по осям предмета…"
        // Копию снимаем на главном потоке: читать буферы ARKit из detached-задачи
        // нельзя, сессия их переписывает прямо во время расчёта.
        let snapshot = SmartBox.snapshot(anchors: Array(anchors.values))
        let token = generation

        Task.detached(priority: .userInitiated) {
            let result = SmartBox.measure(snapshot)
            await MainActor.run {
                guard token == self.generation else { return }
                self.smartBusy = false
                if let result = result {
                    self.smartSize = result.size
                    self.smartMethod = result.method
                    self.smartHint = nil
                    self.status = String(
                        format: "Габарит: %.1f × %.1f × %.1f мм",
                        result.size.x * 1000, result.size.y * 1000, result.size.z * 1000
                    )
                } else {
                    self.smartSize = nil
                    self.smartMethod = nil
                    // Причина важнее молчания: на прогоне 14.12.2026 приложение просто
                    // не показало габарит, и было непонятно — мало граней или обход неполный.
                    let faces = self.faceCount
                    if faces < SmartBox.minPoints {
                        self.smartHint = "мало граней (\(faces) из \(SmartBox.minPoints)) — подойдите ближе и обойдите"
                    } else {
                        self.smartHint = "нет обхода с трёх сторон — обойдите предмет вокруг"
                    }
                    self.status = "Умный габарит не вышел: " + (self.smartHint ?? "")
                }
            }
        }
    }

    private let grabContext = CIContext()

    /// Один кадр камеры в JPEG.
    /// Нужен агенту: Metal-слой ARView не попадает в DVT-скриншот, поэтому по снимку
    /// экрана невозможно понять, на что смотрит камера (14.12.2026 это мешало разбору).
    func grabFrame(to directory: URL, name: String = "grab") -> String? {
        guard let frame = arView?.session.currentFrame else { return nil }
        let image = CIImage(cvPixelBuffer: frame.capturedImage)
        // Без options: у CIImageRepresentationOption нет члена lossyCompressionQuality
        // (первая сборка 0.15.8 упала именно на нём).
        guard let data = grabContext.jpegRepresentation(
            of: image,
            colorSpace: CGColorSpaceCreateDeviceRGB()
        ) else { return nil }
        let url = directory.appendingPathComponent(name + ".jpg")
        do {
            try data.write(to: url)
            return url.lastPathComponent
        } catch {
            return nil
        }
    }

    // MARK: - Экспорт

    func finishAndExport() {
        guard !anchors.isEmpty else {
            errorText = "Меш пуст: LiDAR не увидел поверхность"
            return
        }

        isBusy = true
        arView?.session.pause()
        isScanning = false
        status = "Экспорт…"

        let snapshot = anchors
        let factor = Float(calibrationFactor)
        let knownMM = calibrationKnownMM
        let measuredMM = calibrationMeasuredMM
        let token = generation

        Task.detached(priority: .userInitiated) {
            do {
                let directory = Paths.newScanDirectory(prefix: "lidar")
                let objURL = directory.appendingPathComponent("mesh.obj")
                let stats = try MeshExporter.exportOBJ(anchors: snapshot, to: objURL, scale: factor)

                // STL рядом с OBJ: слайсеры открывают его напрямую, без конвертации.
                // Ошибку STL не глотаем: без файла пользователь на ПК ищет mesh.stl
                // и не понимает, почему его нет, а в meta должны остаться следы.
                let stlURL = directory.appendingPathComponent("mesh.stl")
                var stlNote: String?
                var stlStats: MeshExporter.Stats?
                do {
                    stlStats = try MeshExporter.exportSTL(anchors: snapshot, to: stlURL, scale: factor)
                } catch {
                    stlNote = error.localizedDescription
                    try? FileManager.default.removeItem(at: stlURL)
                }

                var extra: [String: Any] = [:]
                if let stlStats = stlStats {
                    extra["stlFile"] = "mesh.stl"
                    extra["stlTriangles"] = stlStats.faces
                } else {
                    extra["stlError"] = stlNote ?? "STL не создан"
                }
                if let knownMM = knownMM, let measuredMM = measuredMM, abs(factor - 1) > 0.0001 {
                    extra["scaleFactor"] = Double(factor)
                    extra["calibrationKnownMM"] = knownMM
                    extra["calibrationMeasuredMM"] = measuredMM
                    extra["calibrationNote"] = "Mesh vertices are multiplied by scaleFactor: the user measured a known length with the in-app ruler."
                }
                try MeshExporter.writeMeta(to: directory, stats: stats, extra: extra)

                let archive = Paths.zipURL(for: directory)
                try? FileManager.default.removeItem(at: archive)
                try ZipWriter.write(directory: directory, to: archive)

                let size = stats.size
                let calibrated = abs(factor - 1) > 0.0001
                await MainActor.run {
                    // Сессию успели сбросить/перезапустить — результат относится к прошлому скану.
                    guard token == self.generation else { return }
                    self.lastArchive = archive
                    self.isBusy = false
                    let base = String(
                        format: "Готово: %d вершин, габарит %.2f × %.2f × %.2f м",
                        stats.vertices, size.x, size.y, size.z
                    )
                    let suffix = calibrated ? String(format: " (поправка ×%.4f)", factor) : ""
                    let stlSuffix = stlStats == nil ? " · STL не создан" : ""
                    self.status = base + suffix + stlSuffix
                }
            } catch {
                await MainActor.run {
                    guard token == self.generation else { return }
                    self.errorText = error.localizedDescription
                    self.isBusy = false
                    self.status = "Ошибка экспорта"
                }
            }
        }
    }

    // MARK: - Учёт меша

    private func ingest(_ meshes: [ARMeshAnchor]) {
        for mesh in meshes {
            // Кэш локального AABB сбрасываем только когда вершины реально другие
            // (число не совпало): ARKit присылает обновление якоря на каждом кадре,
            // и безусловная инвалидация заставляла recount перечитывать все
            // вершины заново несколько раз в секунду на главном потоке.
            let count = mesh.geometry.vertices.count
            if let cached = anchorBoxes[mesh.identifier], cached.count != count {
                anchorBoxes[mesh.identifier] = nil
            }
            anchors[mesh.identifier] = mesh
        }
        if Date().timeIntervalSince(lastRecount) > 0.25 {
            recount()
            lastRecount = Date()
        }
    }

    private func recount() {
        var vertices = 0
        var faces = 0
        var lo = SIMD3<Float>(repeating: .greatestFiniteMagnitude)
        var hi = SIMD3<Float>(repeating: -Float.greatestFiniteMagnitude)

        for anchor in anchors.values {
            let count = anchor.geometry.vertices.count
            vertices += count
            faces += anchor.geometry.faces.count
            guard count > 0 else { continue }
            let box = worldBox(for: anchor)
            lo = simd_min(lo, box.lo)
            hi = simd_max(hi, box.hi)
        }

        vertexCount = vertices
        faceCount = faces
        anchorCount = anchors.count
        if vertices > 0, lo.x <= hi.x, hi.x.isFinite {
            sizeMeters = hi - lo
        } else {
            sizeMeters = .zero
        }
    }

    /// Габарит одного якоря в мировых координатах.
    private func worldBox(for anchor: ARMeshAnchor) -> (lo: SIMD3<Float>, hi: SIMD3<Float>) {
        let geometry = anchor.geometry
        let count = geometry.vertices.count

        var localLo: SIMD3<Float>
        var localHi: SIMD3<Float>
        if let cached = anchorBoxes[anchor.identifier], cached.count == count {
            localLo = cached.lo
            localHi = cached.hi
        } else {
            let base = geometry.vertices.buffer.contents().advanced(by: geometry.vertices.offset)
            let stride = geometry.vertices.stride
            var lo = SIMD3<Float>(repeating: .greatestFiniteMagnitude)
            var hi = SIMD3<Float>(repeating: -Float.greatestFiniteMagnitude)
            for index in 0..<count {
                let vertex = base.advanced(by: index * stride)
                    .assumingMemoryBound(to: Float32.self)
                let point = SIMD3<Float>(vertex[0], vertex[1], vertex[2])
                // Неконечные вершины ARKit иначе отравляют min/max: одна nan делает
                // габарит nan и он уезжает в интерфейс.
                guard point.x.isFinite, point.y.isFinite, point.z.isFinite else { continue }
                lo = simd_min(lo, point)
                hi = simd_max(hi, point)
            }
            if lo.x > hi.x { lo = .zero; hi = .zero }
            localLo = lo
            localHi = hi
            anchorBoxes[anchor.identifier] = AnchorBox(count: count, lo: lo, hi: hi)
        }

        var worldLo = SIMD3<Float>(repeating: .greatestFiniteMagnitude)
        var worldHi = SIMD3<Float>(repeating: -Float.greatestFiniteMagnitude)
        for x in [localLo.x, localHi.x] {
            for y in [localLo.y, localHi.y] {
                for z in [localLo.z, localHi.z] {
                    let corner = anchor.transform * SIMD4<Float>(x, y, z, 1)
                    let point = SIMD3<Float>(corner.x, corner.y, corner.z)
                    worldLo = simd_min(worldLo, point)
                    worldHi = simd_max(worldHi, point)
                }
            }
        }
        return (worldLo, worldHi)
    }
}

extension MeshScanSession: ARSessionDelegate {

    nonisolated func session(_ session: ARSession, didUpdate anchors: [ARAnchor]) {
        let meshes = anchors.compactMap { $0 as? ARMeshAnchor }
        guard !meshes.isEmpty else { return }
        Task { @MainActor in
            self.ingest(meshes)
        }
    }

    nonisolated func session(_ session: ARSession, didRemove anchors: [ARAnchor]) {
        let identifiers = anchors.compactMap { ($0 as? ARMeshAnchor)?.identifier }
        guard !identifiers.isEmpty else { return }
        Task { @MainActor in
            for identifier in identifiers {
                self.anchors[identifier] = nil
                self.anchorBoxes[identifier] = nil
            }
            self.recount()
        }
    }

    nonisolated func session(_ session: ARSession, cameraDidChangeTrackingState camera: ARCamera) {
        let warning: String?
        switch camera.trackingState {
        case .normal:
            warning = nil
        case .notAvailable:
            warning = "Трекинг недоступен: нужно больше света и деталей"
        case .limited(let reason):
            switch reason {
            case .initializing:
                warning = "Инициализация — поводите телефоном"
            case .excessiveMotion:
                warning = "Слишком быстро — ведите телефон медленнее"
            case .insufficientFeatures:
                warning = "Мало деталей: наведите на текстурированную поверхность"
            case .relocalizing:
                warning = "Восстановление трекинга…"
            @unknown default:
                warning = "Трекинг ограничен"
            }
        @unknown default:
            warning = "Трекинг ограничен"
        }
        let stateText: String
        switch camera.trackingState {
        case .normal: stateText = "normal"
        case .notAvailable: stateText = "notAvailable"
        case .limited(let reason):
            switch reason {
            case .initializing: stateText = "limited:initializing"
            case .excessiveMotion: stateText = "limited:excessiveMotion"
            case .insufficientFeatures: stateText = "limited:insufficientFeatures"
            case .relocalizing: stateText = "limited:relocalizing"
            @unknown default: stateText = "limited:unknown"
            }
        @unknown default: stateText = "unknown"
        }
        Task { @MainActor in
            self.trackingWarning = warning
            self.trackingStateText = stateText
        }
    }

    nonisolated func session(_ session: ARSession, didFailWithError error: Error) {
        let text = error.localizedDescription
        Task { @MainActor in
            self.errorText = text
            self.isScanning = false
            self.status = "Сессия AR остановлена"
        }
    }
}
