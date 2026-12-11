import 'dart:async';
import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/core/broker/paytm_broker_adapter.dart';
import 'package:mobile/core/broker/paytm_oauth_service.dart';
import 'package:mobile/presentation/screens/settings/broker_settings_screen.dart';

void main() {
  group('PaytmOAuthService', () {
    test('normalizes base URLs without duplicating /api/v1 for start and status', () {
      const bases = [
        'https://rahuulradar.duckdns.org',
        'https://rahuulradar.duckdns.org/',
        'https://rahuulradar.duckdns.org/api/v1',
        'https://rahuulradar.duckdns.org/api/v1/',
      ];

      for (final base in bases) {
        final startUri = PaytmOAuthService.buildOAuthEndpointUri(
          baseUrl: base,
          relativeEndpoint: '/brokers/paytm/oauth/start',
        );
        expect(
          startUri.toString(),
          'https://rahuulradar.duckdns.org/api/v1/brokers/paytm/oauth/start',
        );

        final statusUri = PaytmOAuthService.buildOAuthEndpointUri(
          baseUrl: base,
          relativeEndpoint: '/brokers/paytm/oauth/status',
          queryParameters: {'transaction_id': 'tx a+b/c'},
        );
        expect(statusUri.scheme, 'https');
        expect(statusUri.host, 'rahuulradar.duckdns.org');
        expect(statusUri.path, '/api/v1/brokers/paytm/oauth/status');
        expect(statusUri.queryParameters['transaction_id'], 'tx a+b/c');
        expect(statusUri.toString(), contains('transaction_id=tx+a%2Bb%2Fc'));
      }
    });

    test('validates official login URL and rejects unexpected hosts or schemes', () {
      expect(
        PaytmOAuthService.validateLoginUrl(
          'https://login.paytmmoney.com/merchant-login?apiKey=k&state=s',
        ),
        isNotNull,
      );
      expect(
        PaytmOAuthService.validateLoginUrl(
          'http://login.paytmmoney.com/merchant-login?apiKey=k&state=s',
        ),
        isNull,
      );
      expect(
        PaytmOAuthService.validateLoginUrl(
          'https://evil.com/merchant-login?apiKey=k&state=s',
        ),
        isNull,
      );
      expect(
        PaytmOAuthService.validateLoginUrl(
          'https://login.paytmmoney.com.evil.com/merchant-login',
        ),
        isNull,
      );
      expect(
        PaytmOAuthService.validateLoginUrl(
          'https://user:pass@login.paytmmoney.com/merchant-login',
        ),
        isNull,
      );
    });

    test('authenticated start -> browser launch -> PENDING -> COMPLETED', () async {
      final capturedLogs = <String>[];
      final origDebugPrint = debugPrint;
      debugPrint = (String? message, {int? wrapWidth}) {
        if (message != null) capturedLogs.add(message);
      };

      try {
        final launchedUris = <Uri>[];
        final requests = <http.Request>[];
        var statusCalls = 0;

        final mockClient = MockClient((request) async {
          requests.add(request);
          if (request.url.path.endsWith('/oauth/start')) {
            return http.Response(
              jsonEncode({
                'status': 'PENDING',
                'transaction_id': 'tx_123',
                'login_url':
                    'https://login.paytmmoney.com/merchant-login?apiKey=secret_k&state=secret_state',
                'expires_in_seconds': 600,
              }),
              200,
            );
          }
          if (request.url.path.endsWith('/oauth/status')) {
            statusCalls++;
            if (statusCalls == 1) {
              return http.Response(
                jsonEncode({
                  'transaction_id': 'tx_123',
                  'status': 'PENDING',
                  'is_connected': false,
                  'has_expected_client_id': false,
                  'message': 'Waiting',
                }),
                200,
              );
            }
            return http.Response(
              jsonEncode({
                'transaction_id': 'tx_123',
                'status': 'COMPLETED',
                'is_connected': true,
                'has_expected_client_id': true,
                'message': 'Connected',
              }),
              200,
            );
          }
          return http.Response('not found', 404);
        });

        final service = PaytmOAuthService.testing(
          httpClient: mockClient,
          urlLauncher: (uri) async {
            launchedUris.add(uri);
            return true;
          },
          headersProvider: (_) async => {'X-Api-Key': 'radar_secret_key_xyz'},
          baseUrlProvider: () => 'https://rahuulradar.duckdns.org',
        );

        final started = await service.startOAuth();
        expect(started, isTrue);
        expect(service.phase, PaytmOAuthPhase.loginPending);
        expect(service.statusLabel, 'Login Pending');
        expect(launchedUris.single.host, 'login.paytmmoney.com');
        expect(requests.first.headers['X-Api-Key'], 'radar_secret_key_xyz');

        await service.checkStatus();
        expect(service.phase, PaytmOAuthPhase.loginPending);

        await service.checkStatus();
        expect(service.phase, PaytmOAuthPhase.connectedAndVerified);
        expect(service.statusLabel, 'Connected and Verified');
        expect(service.isRealConnectedAndVerified, isTrue);

        final allLogs = capturedLogs.join('\n');
        expect(allLogs, isNot(contains('radar_secret_key_xyz')));
        expect(allLogs, isNot(contains('secret_state')));
        expect(allLogs, isNot(contains('secret_k')));
      } finally {
        debugPrint = origDebugPrint;
      }
    });

    test('rejects unexpected login_url host without launching browser', () async {
      var launched = false;
      final mockClient = MockClient((_) async {
        return http.Response(
          jsonEncode({
            'status': 'PENDING',
            'transaction_id': 'tx_bad',
            'login_url': 'https://phishing.example.com/login',
            'expires_in_seconds': 600,
          }),
          200,
        );
      });

      final service = PaytmOAuthService.testing(
        httpClient: mockClient,
        urlLauncher: (_) async {
          launched = true;
          return true;
        },
        headersProvider: (_) async => {'X-Api-Key': 'key'},
        baseUrlProvider: () => 'https://rahuulradar.duckdns.org',
      );

      final started = await service.startOAuth();
      expect(started, isFalse);
      expect(launched, isFalse);
      expect(service.phase, PaytmOAuthPhase.loginFailed);
    });

    test('missing client_id reports Authenticated — Client ID Configuration Required',
        () async {
      final mockClient = MockClient((request) async {
        if (request.url.path.endsWith('/oauth/start')) {
          return http.Response(
            jsonEncode({
              'status': 'PENDING',
              'transaction_id': 'tx_noclient',
              'login_url': 'https://login.paytmmoney.com/merchant-login?apiKey=k&state=s',
              'expires_in_seconds': 600,
            }),
            200,
          );
        }
        return http.Response(
          jsonEncode({
            'transaction_id': 'tx_noclient',
            'status': 'COMPLETED',
            'is_connected': true,
            'has_expected_client_id': false,
            'message': 'Connected without client id',
          }),
          200,
        );
      });

      final service = PaytmOAuthService.testing(
        httpClient: mockClient,
        urlLauncher: (_) async => true,
        headersProvider: (_) async => {'X-Api-Key': 'key'},
        baseUrlProvider: () => 'https://rahuulradar.duckdns.org',
      );

      expect(await service.startOAuth(), isTrue);
      await service.checkStatus();
      expect(service.phase, PaytmOAuthPhase.authenticatedMissingClientId);
      expect(
        service.statusLabel,
        'Authenticated — Client ID Configuration Required',
      );
      expect(service.isRealConnectedAndVerified, isFalse);
    });

    test('handles FAILED, 404, and expired transactions', () async {
      var now = DateTime.utc(2026, 11, 28, 12, 0, 0);
      var mode = 'FAILED';

      final mockClient = MockClient((request) async {
        if (request.url.path.endsWith('/oauth/start')) {
          return http.Response(
            jsonEncode({
              'status': 'PENDING',
              'transaction_id': 'tx_exp',
              'login_url': 'https://login.paytmmoney.com/merchant-login?apiKey=k&state=s',
              'expires_in_seconds': 600,
            }),
            200,
          );
        }
        if (mode == '404') {
          return http.Response('{"detail":"not found"}', 404);
        }
        return http.Response(
          jsonEncode({
            'transaction_id': 'tx_exp',
            'status': 'FAILED',
            'is_connected': false,
            'has_expected_client_id': false,
            'message': 'Token exchange failed.',
          }),
          200,
        );
      });

      final service = PaytmOAuthService.testing(
        httpClient: mockClient,
        urlLauncher: (_) async => true,
        headersProvider: (_) async => {'X-Api-Key': 'key'},
        baseUrlProvider: () => 'https://rahuulradar.duckdns.org',
        clock: () => now,
      );

      // 1. FAILED status
      await service.startOAuth();
      await service.checkStatus();
      expect(service.phase, PaytmOAuthPhase.loginFailed);

      // 2. 404 status
      mode = '404';
      await service.startOAuth();
      await service.checkStatus();
      expect(service.phase, PaytmOAuthPhase.loginFailed);

      // 3. Client-side 600s expiry
      await service.startOAuth();
      now = now.add(const Duration(seconds: 601));
      await service.checkStatus();
      expect(service.phase, PaytmOAuthPhase.loginFailed);
      expect(service.userMessage, contains('expired'));
    });

    test('duplicate tap protection prevents concurrent startOAuth calls', () async {
      final completer = Completer<http.Response>();
      var startCalls = 0;

      final mockClient = MockClient((_) {
        startCalls++;
        return completer.future;
      });

      final service = PaytmOAuthService.testing(
        httpClient: mockClient,
        urlLauncher: (_) async => true,
        headersProvider: (_) async => {'X-Api-Key': 'key'},
        baseUrlProvider: () => 'https://rahuulradar.duckdns.org',
      );

      final f1 = service.startOAuth();
      final f2 = service.startOAuth();
      expect(await f2, isFalse);

      completer.complete(
        http.Response(
          jsonEncode({
            'status': 'PENDING',
            'transaction_id': 'tx_once',
            'login_url': 'https://login.paytmmoney.com/merchant-login?apiKey=k&state=s',
            'expires_in_seconds': 600,
          }),
          200,
        ),
      );
      expect(await f1, isTrue);
      expect(startCalls, 1);
    });
  });

  group('BrokerSettingsScreen OAuth UI & Lifecycle', () {
    testWidgets(
      'ignores preview PaytmBrokerAdapter.isConnected and handles pause/resume polling',
      (tester) async {
        // Preview adapter has hardcoded isConnected = true, which must NOT fool the OAuth UI.
        expect(PaytmBrokerAdapter.instance.isConnected, isTrue);

        var statusCalls = 0;
        final mockClient = MockClient((request) async {
          if (request.url.path.endsWith('/oauth/start')) {
            return http.Response(
              jsonEncode({
                'status': 'PENDING',
                'transaction_id': 'tx_ui',
                'login_url':
                    'https://login.paytmmoney.com/merchant-login?apiKey=k&state=s',
                'expires_in_seconds': 600,
              }),
              200,
            );
          }
          statusCalls++;
          if (statusCalls == 1) {
            return http.Response(
              jsonEncode({
                'transaction_id': 'tx_ui',
                'status': 'PENDING',
                'is_connected': false,
                'has_expected_client_id': false,
                'message': 'Waiting',
              }),
              200,
            );
          }
          return http.Response(
            jsonEncode({
              'transaction_id': 'tx_ui',
              'status': 'COMPLETED',
              'is_connected': true,
              'has_expected_client_id': true,
              'message': 'Connected',
            }),
            200,
          );
        });

        final service = PaytmOAuthService.testing(
          httpClient: mockClient,
          urlLauncher: (_) async => true,
          headersProvider: (_) async => {'X-Api-Key': 'key'},
          baseUrlProvider: () => 'https://rahuulradar.duckdns.org',
        );

        await tester.pumpWidget(
          MaterialApp(home: BrokerSettingsScreen(oauthService: service)),
        );

        expect(find.text('Not Connected'), findsOneWidget);
        expect(find.text('Connected and Verified'), findsNothing);
        expect(find.byKey(const Key('paytm_oauth_login_button')), findsOneWidget);

        await tester.tap(find.byKey(const Key('paytm_oauth_login_button')));
        await tester.pump();
        expect(find.text('Login Pending'), findsOneWidget);

        // Background pauses polling (no status calls while paused even after 6s)
        tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
        await tester.pump(const Duration(seconds: 6));
        expect(statusCalls, 0);

        // Foreground resume triggers immediate status check (PENDING)
        tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
        await tester.pump();
        expect(statusCalls, 1);
        expect(find.text('Login Pending'), findsOneWidget);

        // Next 5s poll transitions to COMPLETED -> Connected and Verified
        await tester.pump(const Duration(seconds: 5));
        await tester.pump();
        expect(statusCalls, 2);
        expect(find.text('Connected and Verified'), findsOneWidget);
      },
    );
  });
}
