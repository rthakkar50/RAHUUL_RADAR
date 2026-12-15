class QaConfig {
  QaConfig._();

  static const bool isQaMode = bool.fromEnvironment(
    'RR_QA_MODE',
    defaultValue: false,
  );

  static const String rawBaseUrl = String.fromEnvironment(
    'RR_QA_BASE_URL',
    defaultValue: '',
  );

  static const String rawApiKey = String.fromEnvironment(
    'RR_QA_API_KEY',
    defaultValue: '',
  );

  static const Set<String> approvedLoopbackHosts = {
    '127.0.0.1',
    'localhost',
    '::1',
  };

  static bool isApprovedLoopbackUrl(String rawUrl) {
    final trimmed = rawUrl.trim();
    if (trimmed.isEmpty) return false;
    final uri = Uri.tryParse(trimmed);
    if (uri == null || !uri.hasScheme) return false;
    if (uri.scheme.toLowerCase() != 'http') return false;
    final host = uri.host.toLowerCase();
    return approvedLoopbackHosts.contains(host);
  }

  static String resolveQaBaseUrl(String rawUrl) {
    if (!isApprovedLoopbackUrl(rawUrl)) {
      throw StateError(
        'RR_QA_MODE requires an approved loopback http://127.0.0.1 or http://localhost RR_QA_BASE_URL.',
      );
    }
    var clean = rawUrl.trim();
    while (clean.endsWith('/')) {
      clean = clean.substring(0, clean.length - 1);
    }
    if (clean.endsWith('/api/v1')) {
      return clean;
    }
    return '$clean/api/v1';
  }

  static String resolveQaOrigin(String rawUrl) {
    final base = resolveQaBaseUrl(rawUrl);
    return base.endsWith('/api/v1')
        ? base.substring(0, base.length - '/api/v1'.length)
        : base;
  }

  static String get validatedBaseUrl => resolveQaBaseUrl(rawBaseUrl);

  static String get validatedOrigin => resolveQaOrigin(rawBaseUrl);

  static String get validatedApiKey {
    final trimmed = rawApiKey.trim();
    if (trimmed.isEmpty) {
      throw StateError('RR_QA_MODE requires a non-empty RR_QA_API_KEY.');
    }
    return trimmed;
  }
}
