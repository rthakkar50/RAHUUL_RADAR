import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:mobile/core/network/network_manager.dart';
import 'package:mobile/core/network/api_config.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  late NetworkManager productionManager;

  setUp(() {
    productionManager = NetworkManager.instance;
    productionManager.clearCachedTradingKey();
    productionManager.clearCachedAdminToken();
    productionManager.setEnvForTesting('Production');
    productionManager.setActiveUrlForTesting(NetworkManager.defaultProductionUrl);
    SharedPreferences.setMockInitialValues({});
  });

  tearDown(() {
    productionManager.clearCachedTradingKey();
    productionManager.clearCachedAdminToken();
    productionManager.setEnvForTesting('Production');
    productionManager.setActiveUrlForTesting(NetworkManager.defaultProductionUrl);
  });

  group('STEP 220 — Admin Network Authentication & Redirect Security Suite (T01–T42)', () {
    // ─────────────────────────────────────────────────────────────────────────
    // Group 1: Production Singleton & Empty Allowlist (Fail-Closed Policy)
    // ─────────────────────────────────────────────────────────────────────────
    test('T01: Production singleton has empty allowlist and fails closed', () {
      expect(productionManager.approvedAdminOrigins, isEmpty);
      expect(productionManager.isTrustedAdminTarget('https://api.rahuulradar.com'), isFalse);
      expect(productionManager.isTrustedAdminTarget('https://92.4.85.236'), isFalse);
    });

    test('T02: adminHeaders() fails closed on configured production domain', () {
      productionManager.setCachedAdminTokenForTesting('secret_admin_token_prod');
      final headers = productionManager.adminHeaders(
        targetUrl: 'https://api.rahuulradar.com/api/v1/risk/kill-switch/deactivate',
      );
      expect(headers.containsKey('X-Admin-Token'), isFalse);
      expect(headers['User-Agent'], equals('FlutterApp'));
      expect(headers['Accept'], equals('application/json'));
    });

    test('T03: adminHeaders() fails closed on reserved IP pending TLS verification', () {
      productionManager.setCachedAdminTokenForTesting('secret_admin_token_prod');
      final headers = productionManager.adminHeaders(
        targetUrl: 'https://92.4.85.236:443/api/v1/risk/auto-trading/enable',
      );
      expect(headers.containsKey('X-Admin-Token'), isFalse);
    });

    test('T04: Permanent prohibition of old ephemeral HTTP IP (80.225.242.87)', () {
      productionManager.setCachedAdminTokenForTesting('secret_admin_token_prod');
      expect(productionManager.isTrustedAdminTarget('http://80.225.242.87:8000'), isFalse);
      final headers = productionManager.adminHeaders(
        targetUrl: 'http://80.225.242.87:8000/api/v1/admin/routes',
      );
      expect(headers.containsKey('X-Admin-Token'), isFalse);
    });

    // ─────────────────────────────────────────────────────────────────────────
    // Group 2: Isolated Instance & Target Origin Validation
    // ─────────────────────────────────────────────────────────────────────────
    test('T05: Isolated instance attaches X-Admin-Token for injected approved origin', () {
      final isolatedManager = NetworkManager.isolated(
        approvedAdminOrigins: {'https://verified-admin.rahuulradar.com:443'},
      );
      isolatedManager.setCachedAdminTokenForTesting('test_admin_token_verified');

      expect(isolatedManager.isTrustedAdminTarget('https://verified-admin.rahuulradar.com/api/v1/risk'), isTrue);
      expect(isolatedManager.isTrustedAdminTarget('https://verified-admin.rahuulradar.com:443/api/v1/risk'), isTrue);

      final headers = isolatedManager.adminHeaders(
        targetUrl: 'https://verified-admin.rahuulradar.com/api/v1/risk/kill-switch/deactivate',
      );
      expect(headers['X-Admin-Token'], equals('test_admin_token_verified'));
    });

    test('T06: Port mismatch on approved host is rejected', () {
      final isolatedManager = NetworkManager.isolated(
        approvedAdminOrigins: {'https://verified-admin.rahuulradar.com:443'},
      );
      isolatedManager.setCachedAdminTokenForTesting('test_admin_token_verified');

      expect(isolatedManager.isTrustedAdminTarget('https://verified-admin.rahuulradar.com:8443/api/v1'), isFalse);
      final headers = isolatedManager.adminHeaders(
        targetUrl: 'https://verified-admin.rahuulradar.com:8443/api/v1',
      );
      expect(headers.containsKey('X-Admin-Token'), isFalse);
    });

    test('T07: Plaintext HTTP on approved host is rejected', () {
      final isolatedManager = NetworkManager.isolated(
        approvedAdminOrigins: {'https://verified-admin.rahuulradar.com:443'},
      );
      isolatedManager.setCachedAdminTokenForTesting('test_admin_token_verified');

      expect(isolatedManager.isTrustedAdminTarget('http://verified-admin.rahuulradar.com/api/v1'), isFalse);
      final headers = isolatedManager.adminHeaders(
        targetUrl: 'http://verified-admin.rahuulradar.com/api/v1',
      );
      expect(headers.containsKey('X-Admin-Token'), isFalse);
    });

    test('T08: Unapproved HTTPS host on isolated instance is rejected', () {
      final isolatedManager = NetworkManager.isolated(
        approvedAdminOrigins: {'https://verified-admin.rahuulradar.com:443'},
      );
      isolatedManager.setCachedAdminTokenForTesting('test_admin_token_verified');

      expect(isolatedManager.isTrustedAdminTarget('https://attacker-domain.com/api/v1'), isFalse);
      final headers = isolatedManager.adminHeaders(
        targetUrl: 'https://attacker-domain.com/api/v1',
      );
      expect(headers.containsKey('X-Admin-Token'), isFalse);
    });

    test('T09: URL with embedded user credentials (userInfo) is rejected', () {
      final isolatedManager = NetworkManager.isolated(
        approvedAdminOrigins: {'https://verified-admin.rahuulradar.com:443'},
      );
      isolatedManager.setCachedAdminTokenForTesting('test_admin_token_verified');

      expect(isolatedManager.isTrustedAdminTarget('https://user:pass@verified-admin.rahuulradar.com/api/v1'), isFalse);
      final headers = isolatedManager.adminHeaders(
        targetUrl: 'https://user:pass@verified-admin.rahuulradar.com/api/v1',
      );
      expect(headers.containsKey('X-Admin-Token'), isFalse);
    });

    test('T10: URL with domain spoofing in userInfo is rejected', () {
      final isolatedManager = NetworkManager.isolated(
        approvedAdminOrigins: {'https://verified-admin.rahuulradar.com:443'},
      );
      isolatedManager.setCachedAdminTokenForTesting('test_admin_token_verified');

      expect(isolatedManager.isTrustedAdminTarget('https://verified-admin.rahuulradar.com@evil.com/api/v1'), isFalse);
      final headers = isolatedManager.adminHeaders(
        targetUrl: 'https://verified-admin.rahuulradar.com@evil.com/api/v1',
      );
      expect(headers.containsKey('X-Admin-Token'), isFalse);
    });

    // ─────────────────────────────────────────────────────────────────────────
    // Group 3: Header Segregation & Isolation
    // ─────────────────────────────────────────────────────────────────────────
    test('T11: defaultHeaders() strips caller-injected X-Admin-Token on HTTPS & HTTP', () {
      final httpsHeaders = productionManager.defaultHeaders(
        extraHeaders: {'X-Admin-Token': 'caller_leaked_token'},
        targetUrl: 'https://api.rahuulradar.com',
      );
      expect(httpsHeaders.containsKey('X-Admin-Token'), isFalse);

      final httpHeaders = productionManager.defaultHeaders(
        extraHeaders: {'x-admin-token': 'caller_leaked_token'},
        targetUrl: 'http://80.225.242.87:8000',
      );
      expect(httpHeaders.containsKey('x-admin-token'), isFalse);
      expect(httpHeaders.containsKey('X-Admin-Token'), isFalse);
    });

    test('T12: defaultHeaders() strips matching Admin Bearer Authorization', () {
      productionManager.setCachedAdminTokenForTesting('master_admin_token_secret');

      final headers = productionManager.defaultHeaders(
        extraHeaders: {'Authorization': 'Bearer master_admin_token_secret'},
        targetUrl: 'https://api.rahuulradar.com',
      );
      expect(headers.containsKey('Authorization'), isFalse);
    });

    test('T13: defaultHeaders() preserves unrelated OAuth Bearer', () {
      productionManager.setCachedAdminTokenForTesting('master_admin_token_secret');

      final headers = productionManager.defaultHeaders(
        extraHeaders: {'Authorization': 'Bearer user_oauth_token_xyz'},
        targetUrl: 'https://api.rahuulradar.com',
      );
      expect(headers['Authorization'], equals('Bearer user_oauth_token_xyz'));
    });

    test('T14: adminHeaders() never attaches Trading Key (X-Api-Key)', () {
      final isolatedManager = NetworkManager.isolated(
        approvedAdminOrigins: {'https://verified-admin.rahuulradar.com:443'},
      );
      isolatedManager.setCachedTradingKeyForTesting('routine_trading_key_123');
      isolatedManager.setCachedAdminTokenForTesting('admin_token_456');

      final headers = isolatedManager.adminHeaders(
        extraHeaders: {'X-Api-Key': 'explicit_caller_trading_key'},
        targetUrl: 'https://verified-admin.rahuulradar.com/api/v1/risk',
      );

      expect(headers['X-Admin-Token'], equals('admin_token_456'));
      expect(headers.containsKey('X-Api-Key'), isFalse);
    });

    test('T15: adminHeaders() ignores caller-injected X-Admin-Token override', () {
      final isolatedManager = NetworkManager.isolated(
        approvedAdminOrigins: {'https://verified-admin.rahuulradar.com:443'},
      );
      isolatedManager.setCachedAdminTokenForTesting('genuine_keystore_admin_token');

      final headers = isolatedManager.adminHeaders(
        extraHeaders: {'X-Admin-Token': 'attacker_forged_override'},
        targetUrl: 'https://verified-admin.rahuulradar.com/api/v1/risk',
      );

      expect(headers['X-Admin-Token'], equals('genuine_keystore_admin_token'));
    });

    test('T16: adminHeaders() strips caller Authorization on approved HTTPS', () {
      final isolatedManager = NetworkManager.isolated(
        approvedAdminOrigins: {'https://verified-admin.rahuulradar.com:443'},
      );
      isolatedManager.setCachedAdminTokenForTesting('genuine_keystore_admin_token');

      final headers = isolatedManager.adminHeaders(
        extraHeaders: {'Authorization': 'Bearer rogue_bearer_token'},
        targetUrl: 'https://verified-admin.rahuulradar.com/api/v1/risk',
      );

      expect(headers['X-Admin-Token'], equals('genuine_keystore_admin_token'));
      expect(headers.containsKey('Authorization'), isFalse);
    });

    test('T17: adminHeaders() strips Admin Bearer on untrusted target', () {
      final isolatedManager = NetworkManager.isolated(
        approvedAdminOrigins: {'https://verified-admin.rahuulradar.com:443'},
      );
      isolatedManager.setCachedAdminTokenForTesting('genuine_keystore_admin_token');

      final headers = isolatedManager.adminHeaders(
        extraHeaders: {'Authorization': 'Bearer genuine_keystore_admin_token'},
        targetUrl: 'https://untrusted-host.com/api/v1/risk',
      );

      expect(headers.containsKey('X-Admin-Token'), isFalse);
      expect(headers.containsKey('Authorization'), isFalse);
    });

    // ─────────────────────────────────────────────────────────────────────────
    // Group 4: Instance Hermeticity & State Isolation
    // ─────────────────────────────────────────────────────────────────────────
    test('T18: Two isolated instances share zero credentials or approved origins', () {
      final instanceA = NetworkManager.isolated(
        approvedAdminOrigins: {'https://host-a.com:443'},
      );
      instanceA.setCachedAdminTokenForTesting('token_a');

      final instanceB = NetworkManager.isolated(
        approvedAdminOrigins: {'https://host-b.com:443'},
      );
      instanceB.setCachedAdminTokenForTesting('token_b');

      expect(instanceA.isTrustedAdminTarget('https://host-a.com'), isTrue);
      expect(instanceA.isTrustedAdminTarget('https://host-b.com'), isFalse);

      expect(instanceB.isTrustedAdminTarget('https://host-b.com'), isTrue);
      expect(instanceB.isTrustedAdminTarget('https://host-a.com'), isFalse);

      final headersA = instanceA.adminHeaders(targetUrl: 'https://host-a.com');
      final headersB = instanceB.adminHeaders(targetUrl: 'https://host-b.com');

      expect(headersA['X-Admin-Token'], equals('token_a'));
      expect(headersB['X-Admin-Token'], equals('token_b'));
    });

    // ─────────────────────────────────────────────────────────────────────────
    // Group 5: Legacy Static Sanitizer Backward Compatibility
    // ─────────────────────────────────────────────────────────────────────────
    test('T19: Static sanitizeHeadersForRedirect() compiles without caller changes', () {
      final sanitized = NetworkManager.sanitizeHeadersForRedirect(
        headers: {'User-Agent': 'FlutterApp'},
        originalUri: Uri.parse('https://api.rahuulradar.com/api/v1/orders'),
        redirectUri: Uri.parse('https://api.rahuulradar.com/api/v1/orders/2'),
      );
      expect(sanitized['User-Agent'], equals('FlutterApp'));
    });

    test('T20: Static sanitizer preserves exact X-Api-Key behavior', () {
      final crossOrigin = NetworkManager.sanitizeHeadersForRedirect(
        headers: {'X-Api-Key': 'routine_key_123', 'User-Agent': 'FlutterApp'},
        originalUri: Uri.parse('https://api.rahuulradar.com/api/v1/orders'),
        redirectUri: Uri.parse('https://external-site.com/api/v1/orders'),
      );
      expect(crossOrigin.containsKey('X-Api-Key'), isFalse);
      expect(crossOrigin['User-Agent'], equals('FlutterApp'));

      final sameOrigin = NetworkManager.sanitizeHeadersForRedirect(
        headers: {'X-Api-Key': 'routine_key_123', 'User-Agent': 'FlutterApp'},
        originalUri: Uri.parse('https://api.rahuulradar.com/api/v1/orders'),
        redirectUri: Uri.parse('https://api.rahuulradar.com/api/v1/orders/target'),
      );
      expect(sameOrigin['X-Api-Key'], equals('routine_key_123'));
    });

    test('T21: Static sanitizer never forwards X-Admin-Token', () {
      final sanitized = NetworkManager.sanitizeHeadersForRedirect(
        headers: {
          'X-Admin-Token': 'leaked_admin_token',
          'X-Api-Key': 'trading_key',
        },
        originalUri: Uri.parse('https://api.rahuulradar.com/api/v1/orders'),
        redirectUri: Uri.parse('https://api.rahuulradar.com/api/v1/orders/target'),
      );
      expect(sanitized.containsKey('X-Admin-Token'), isFalse);
      expect(sanitized['X-Api-Key'], equals('trading_key'));
    });

    test('T22: Static sanitizer removes unrelated OAuth Bearer on cross-origin', () {
      final sanitized = NetworkManager.sanitizeHeadersForRedirect(
        headers: {'Authorization': 'Bearer oauth_session_token'},
        originalUri: Uri.parse('https://api.rahuulradar.com/api/v1/orders'),
        redirectUri: Uri.parse('https://external-broker.com/api/v1/orders'),
      );
      expect(sanitized.containsKey('Authorization'), isFalse);
    });

    test('T23: Static sanitizer removes unrelated OAuth Bearer on downgrade', () {
      final sanitized = NetworkManager.sanitizeHeadersForRedirect(
        headers: {'Authorization': 'Bearer oauth_session_token'},
        originalUri: Uri.parse('https://api.rahuulradar.com/api/v1/orders'),
        redirectUri: Uri.parse('http://api.rahuulradar.com/api/v1/orders'),
      );
      expect(sanitized.containsKey('Authorization'), isFalse);
    });

    test('T24: Static sanitizer removes all Authorization on unsafe destination', () {
      final sanitized = NetworkManager.sanitizeHeadersForRedirect(
        headers: {'Authorization': 'Basic dXNlcjpwYXNz'},
        originalUri: Uri.parse('https://api.rahuulradar.com/api/v1/orders'),
        redirectUri: Uri.parse('http://80.225.242.87:8000/api/v1/orders'),
      );
      expect(sanitized.containsKey('Authorization'), isFalse);
    });

    // ─────────────────────────────────────────────────────────────────────────
    // Group 6: Instance-Bound Admin Redirect Sanitizer
    // ─────────────────────────────────────────────────────────────────────────
    test('T25: Production singleton instance redirect sanitizer fails closed', () {
      productionManager.setCachedAdminTokenForTesting('prod_token_test');
      final sanitized = productionManager.sanitizeHeadersForRedirectWithAdmin(
        headers: {
          'X-Admin-Token': 'prod_token_test',
          'Authorization': 'Bearer prod_token_test',
        },
        originalUri: Uri.parse('https://api.rahuulradar.com/api/v1/risk'),
        redirectUri: Uri.parse('https://api.rahuulradar.com/api/v1/risk/next'),
      );
      expect(sanitized.containsKey('X-Admin-Token'), isFalse);
      expect(sanitized.containsKey('Authorization'), isFalse);
    });

    test('T26: Instance sanitizer strips unrelated OAuth Bearer on cross-origin', () {
      final isolatedManager = NetworkManager.isolated(
        approvedAdminOrigins: {'https://verified-admin.rahuulradar.com:443'},
      );
      isolatedManager.setCachedAdminTokenForTesting('admin_token');

      final sanitized = isolatedManager.sanitizeHeadersForRedirectWithAdmin(
        headers: {'Authorization': 'Bearer oauth_session_token'},
        originalUri: Uri.parse('https://verified-admin.rahuulradar.com/api/v1/risk'),
        redirectUri: Uri.parse('https://external-broker.com/api/v1/risk'),
      );
      expect(sanitized.containsKey('Authorization'), isFalse);
    });

    test('T27: Instance sanitizer strips unrelated OAuth Bearer on downgrade', () {
      final isolatedManager = NetworkManager.isolated(
        approvedAdminOrigins: {'https://verified-admin.rahuulradar.com:443'},
      );
      isolatedManager.setCachedAdminTokenForTesting('admin_token');

      final sanitized = isolatedManager.sanitizeHeadersForRedirectWithAdmin(
        headers: {'Authorization': 'Bearer oauth_session_token'},
        originalUri: Uri.parse('https://verified-admin.rahuulradar.com/api/v1/risk'),
        redirectUri: Uri.parse('http://verified-admin.rahuulradar.com/api/v1/risk'),
      );
      expect(sanitized.containsKey('Authorization'), isFalse);
    });

    test('T28: Instance sanitizer strips all Authorization on unapproved HTTPS', () {
      final isolatedManager = NetworkManager.isolated(
        approvedAdminOrigins: {'https://verified-admin.rahuulradar.com:443'},
      );
      isolatedManager.setCachedAdminTokenForTesting('admin_token');

      final sanitized = isolatedManager.sanitizeHeadersForRedirectWithAdmin(
        headers: {'Authorization': 'Bearer some_token'},
        originalUri: Uri.parse('https://unapproved-site.com/api/v1/risk'),
        redirectUri: Uri.parse('https://unapproved-site.com/api/v1/risk/next'),
      );
      expect(sanitized.containsKey('Authorization'), isFalse);
    });

    test('T29: Same-origin approved HTTPS preserves unrelated OAuth Bearer', () {
      final isolatedManager = NetworkManager.isolated(
        approvedAdminOrigins: {'https://verified-admin.rahuulradar.com:443'},
      );
      isolatedManager.setCachedAdminTokenForTesting('admin_token');

      final sanitized = isolatedManager.sanitizeHeadersForRedirectWithAdmin(
        headers: {'Authorization': 'Bearer oauth_session_token'},
        originalUri: Uri.parse('https://verified-admin.rahuulradar.com/api/v1/risk'),
        redirectUri: Uri.parse('https://verified-admin.rahuulradar.com/api/v1/risk/next'),
      );
      expect(sanitized['Authorization'], equals('Bearer oauth_session_token'));
    });

    test('T30: Same-origin approved HTTPS preserves matching Admin Bearer', () {
      final isolatedManager = NetworkManager.isolated(
        approvedAdminOrigins: {'https://verified-admin.rahuulradar.com:443'},
      );
      isolatedManager.setCachedAdminTokenForTesting('trusted_admin_token');

      final sanitized = isolatedManager.sanitizeHeadersForRedirectWithAdmin(
        headers: {'Authorization': 'Bearer trusted_admin_token'},
        originalUri: Uri.parse('https://verified-admin.rahuulradar.com/api/v1/risk'),
        redirectUri: Uri.parse('https://verified-admin.rahuulradar.com/api/v1/risk/next'),
      );
      expect(sanitized['Authorization'], equals('Bearer trusted_admin_token'));
    });

    test('T31: Lowercase bearer scheme recognized and preserved on approved HTTPS', () {
      final isolatedManager = NetworkManager.isolated(
        approvedAdminOrigins: {'https://verified-admin.rahuulradar.com:443'},
      );
      isolatedManager.setCachedAdminTokenForTesting('trusted_admin_token');

      final preserved = isolatedManager.sanitizeHeadersForRedirectWithAdmin(
        headers: {'Authorization': 'bearer trusted_admin_token'},
        originalUri: Uri.parse('https://verified-admin.rahuulradar.com/api/v1/risk'),
        redirectUri: Uri.parse('https://verified-admin.rahuulradar.com/api/v1/risk/next'),
      );
      expect(preserved['Authorization'], equals('bearer trusted_admin_token'));

      final strippedOnUnsafe = isolatedManager.sanitizeHeadersForRedirectWithAdmin(
        headers: {'Authorization': 'bearer trusted_admin_token'},
        originalUri: Uri.parse('https://verified-admin.rahuulradar.com/api/v1/risk'),
        redirectUri: Uri.parse('http://verified-admin.rahuulradar.com/api/v1/risk'),
      );
      expect(strippedOnUnsafe.containsKey('Authorization'), isFalse);
    });

    test('T32: Uppercase BEARER scheme recognized and preserved on approved HTTPS', () {
      final isolatedManager = NetworkManager.isolated(
        approvedAdminOrigins: {'https://verified-admin.rahuulradar.com:443'},
      );
      isolatedManager.setCachedAdminTokenForTesting('trusted_admin_token');

      final preserved = isolatedManager.sanitizeHeadersForRedirectWithAdmin(
        headers: {'Authorization': 'BEARER trusted_admin_token'},
        originalUri: Uri.parse('https://verified-admin.rahuulradar.com/api/v1/risk'),
        redirectUri: Uri.parse('https://verified-admin.rahuulradar.com/api/v1/risk/next'),
      );
      expect(preserved['Authorization'], equals('BEARER trusted_admin_token'));

      final strippedOnCross = isolatedManager.sanitizeHeadersForRedirectWithAdmin(
        headers: {'Authorization': 'BEARER trusted_admin_token'},
        originalUri: Uri.parse('https://verified-admin.rahuulradar.com/api/v1/risk'),
        redirectUri: Uri.parse('https://external-broker.com/api/v1/risk'),
      );
      expect(strippedOnCross.containsKey('Authorization'), isFalse);
    });

    test('T33: Bearer token comparison is strictly case-sensitive', () {
      final isolatedManager = NetworkManager.isolated(
        approvedAdminOrigins: {'https://verified-admin.rahuulradar.com:443'},
      );
      isolatedManager.setCachedAdminTokenForTesting('exact_admin_token');

      // Different case token should be treated as non-matching
      expect(
        NetworkManager.isMatchingBearer('Bearer EXACT_ADMIN_TOKEN', 'exact_admin_token'),
        isFalse,
      );

      final crossOrigin = isolatedManager.sanitizeHeadersForRedirectWithAdmin(
        headers: {'Authorization': 'Bearer EXACT_ADMIN_TOKEN'},
        originalUri: Uri.parse('https://verified-admin.rahuulradar.com/api/v1/risk'),
        redirectUri: Uri.parse('https://external-site.com/api/v1/risk'),
      );
      expect(crossOrigin.containsKey('Authorization'), isFalse);
    });

    test('T34: Caller-injected / mismatched X-Admin-Token is stripped on redirect', () {
      final isolatedManager = NetworkManager.isolated(
        approvedAdminOrigins: {'https://verified-admin.rahuulradar.com:443'},
      );
      isolatedManager.setCachedAdminTokenForTesting('real_token');

      final sanitized = isolatedManager.sanitizeHeadersForRedirectWithAdmin(
        headers: {'X-Admin-Token': 'forged_token'},
        originalUri: Uri.parse('https://verified-admin.rahuulradar.com/api/v1/risk'),
        redirectUri: Uri.parse('https://verified-admin.rahuulradar.com/api/v1/risk/next'),
      );
      expect(sanitized.containsKey('X-Admin-Token'), isFalse);
    });

    test('T35: Verified same-origin HTTPS preserves matching X-Admin-Token', () {
      final isolatedManager = NetworkManager.isolated(
        approvedAdminOrigins: {'https://verified-admin.rahuulradar.com:443'},
      );
      isolatedManager.setCachedAdminTokenForTesting('real_token');

      final sanitized = isolatedManager.sanitizeHeadersForRedirectWithAdmin(
        headers: {'X-Admin-Token': 'real_token'},
        originalUri: Uri.parse('https://verified-admin.rahuulradar.com/api/v1/risk'),
        redirectUri: Uri.parse('https://verified-admin.rahuulradar.com/api/v1/risk/next'),
      );
      expect(sanitized['X-Admin-Token'], equals('real_token'));
    });

    test('T36: Verified same-origin HTTPS preserves both Admin headers', () {
      final isolatedManager = NetworkManager.isolated(
        approvedAdminOrigins: {'https://verified-admin.rahuulradar.com:443'},
      );
      isolatedManager.setCachedAdminTokenForTesting('master_key');

      final sanitized = isolatedManager.sanitizeHeadersForRedirectWithAdmin(
        headers: {
          'X-Admin-Token': 'master_key',
          'Authorization': 'Bearer master_key',
        },
        originalUri: Uri.parse('https://verified-admin.rahuulradar.com/api/v1/risk'),
        redirectUri: Uri.parse('https://verified-admin.rahuulradar.com/api/v1/risk/next'),
      );
      expect(sanitized['X-Admin-Token'], equals('master_key'));
      expect(sanitized['Authorization'], equals('Bearer master_key'));
    });

    // ─────────────────────────────────────────────────────────────────────────
    // Group 7: Duplicate-Header Resilience
    // ─────────────────────────────────────────────────────────────────────────
    test('T37: Static sanitizer with mixed-case duplicate Authorization keys', () {
      productionManager.setCachedAdminTokenForTesting('test_singleton_admin_token');

      final sanitized = NetworkManager.sanitizeHeadersForRedirect(
        headers: {
          'authorization': 'Bearer unrelated_oauth_jwt',
          'Authorization': 'Bearer test_singleton_admin_token',
        },
        originalUri: Uri.parse('https://api.rahuulradar.com/api/v1/orders'),
        redirectUri: Uri.parse('https://api.rahuulradar.com/api/v1/orders/target'),
      );

      expect(sanitized['authorization'], equals('Bearer unrelated_oauth_jwt'));
      expect(sanitized.containsKey('Authorization'), isFalse);
    });

    test('T38: Instance sanitizer with conflicting duplicate X-Admin-Token keys', () {
      final isolatedManager = NetworkManager.isolated(
        approvedAdminOrigins: {'https://verified-admin.rahuulradar.com:443'},
      );
      isolatedManager.setCachedAdminTokenForTesting('real_token');

      final sanitized = isolatedManager.sanitizeHeadersForRedirectWithAdmin(
        headers: {
          'x-admin-token': 'real_token',
          'X-Admin-Token': 'attacker_conflicting_token',
        },
        originalUri: Uri.parse('https://verified-admin.rahuulradar.com/api/v1/risk'),
        redirectUri: Uri.parse('https://verified-admin.rahuulradar.com/api/v1/risk/next'),
      );

      expect(sanitized.containsKey('x-admin-token'), isFalse);
      expect(sanitized.containsKey('X-Admin-Token'), isFalse);
    });

    test('T39: Instance sanitizer with multiple matching duplicate token keys collapses to one', () {
      final isolatedManager = NetworkManager.isolated(
        approvedAdminOrigins: {'https://verified-admin.rahuulradar.com:443'},
      );
      isolatedManager.setCachedAdminTokenForTesting('real_token');

      final sanitized = isolatedManager.sanitizeHeadersForRedirectWithAdmin(
        headers: {
          'x-admin-token': 'real_token',
          'X-ADMIN-TOKEN': 'real_token',
        },
        originalUri: Uri.parse('https://verified-admin.rahuulradar.com/api/v1/risk'),
        redirectUri: Uri.parse('https://verified-admin.rahuulradar.com/api/v1/risk/next'),
      );

      final adminEntries = sanitized.entries
          .where((e) => e.key.toLowerCase() == 'x-admin-token')
          .toList();

      expect(adminEntries.length, equals(1));
      expect(adminEntries.first.key, equals('X-Admin-Token'));
      expect(adminEntries.first.value, equals('real_token'));
    });

    // ─────────────────────────────────────────────────────────────────────────
    // Group 8: ApiConfig Facade Delegations
    // ─────────────────────────────────────────────────────────────────────────
    test('T40: ApiConfig.adminHeaders() delegates to NetworkManager.instance', () {
      productionManager.setCachedAdminTokenForTesting('facade_test_token');

      final headers = ApiConfig.adminHeaders(
        targetUrl: 'https://api.rahuulradar.com/api/v1/risk',
      );
      // Since productionManager has empty allowlist, it fails closed
      expect(headers.containsKey('X-Admin-Token'), isFalse);
      expect(headers['User-Agent'], equals('FlutterApp'));
    });

    test('T41: ApiConfig.isTrustedAdminTarget() delegates to NetworkManager.instance', () {
      expect(ApiConfig.isTrustedAdminTarget('https://api.rahuulradar.com'), isFalse);
      expect(ApiConfig.isTrustedAdminTarget('http://80.225.242.87:8000'), isFalse);
    });

    test('T42: ApiConfig.sanitizeHeadersForRedirectWithAdmin() delegates to instance sanitizer', () {
      productionManager.setCachedAdminTokenForTesting('facade_test_token');

      final sanitized = ApiConfig.sanitizeHeadersForRedirectWithAdmin(
        headers: {'X-Admin-Token': 'facade_test_token'},
        originalUri: Uri.parse('https://api.rahuulradar.com/api/v1/risk'),
        redirectUri: Uri.parse('https://api.rahuulradar.com/api/v1/risk/next'),
      );

      // Fails closed on production singleton
      expect(sanitized.containsKey('X-Admin-Token'), isFalse);
    });
  });
}
