import Foundation
import Vision
import ImageIO

struct Observation: Codable {
    let text: String
    let confidence: Float
    let x: Double
    let y: Double
    let width: Double
    let height: Double
}
do {
    guard CommandLine.arguments.count == 2 else { throw NSError(domain: "OCR", code: 1) }
    let imageURL = URL(fileURLWithPath: CommandLine.arguments[1])
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["zh-Hant", "en-US"]
    request.usesLanguageCorrection = false
    request.minimumTextHeight = 0.008
    try VNImageRequestHandler(url: imageURL).perform([request])
    let rows: [Observation] = (request.results ?? []).compactMap { observation in
        guard let text = observation.topCandidates(1).first else { return nil }
        let rect = observation.boundingBox
        return Observation(text: text.string, confidence: text.confidence, x: rect.minX, y: 1 - rect.maxY, width: rect.width, height: rect.height)
    }
    let data = try JSONEncoder().encode(rows)
    FileHandle.standardOutput.write(data)
} catch {
    FileHandle.standardError.write(Data("OCR_FAILED\n".utf8))
    exit(1)
}
