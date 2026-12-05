// Local page OCR using the Vision framework bundled with macOS.
ObjC.import("Vision");
function readPage(path) {
    const url = $.NSURL.fileURLWithPath(path);
    const handler = $.VNImageRequestHandler.alloc.initWithURLOptions(url, $({}));
    const request = $.VNRecognizeTextRequest.alloc.init;
    request.recognitionLanguages = $(["zh-Hans", "zh-Hant", "en-US"]);
    request.recognitionLevel = 0;  // VNRequestTextRecognitionLevelAccurate
    const error = Ref();
    if (!handler.performRequestsError($([request]), error)) {
        throw Error("Vision could not read the page");
    }
    const lines = [];
    const results = request.results;
    for (let n = 0; n < results.count; n++) {
        const candidates = results.objectAtIndex(n).topCandidates(1);
        if (candidates.count) lines.push(ObjC.unwrap(candidates.firstObject.string));
    }
    return lines.join("\n");
}

function run(paths) {
    return JSON.stringify(paths.map(function (path) {
        try { return readPage(path); } catch (error) { return ""; }
    }));
}
