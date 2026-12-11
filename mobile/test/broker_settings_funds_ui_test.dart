import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/core/broker/paytm_oauth_service.dart';
import 'package:mobile/data/repositories/broker_orchestrator.dart';
import 'package:mobile/presentation/screens/settings/broker_settings_screen.dart';

PaytmOAuthService _makeIdleOAuthService() {
  return PaytmOAuthService.testing(
    httpClient: MockClient((_) async => http.Response('{}', 200)),
    urlLauncher: (_) async => true,
    headersProvider: (_) async => {'X-Api-Key': 'test'},
    baseUrlProvider: () => 'https://rahuulradar.duckdns.org/api/v1',
  );
}

void main() {
  group('MOBILE-BROKER-STAGE-03 — Live Funds UI Integration', () {
    testWidgets(
      '1-3, 7-10. Renders real funds, -- for null, 0.00 for zero, masked account, Expiry Unavailable, NOT_CONFIGURED',
      (tester) async {
        final client = MockClient((req) async {
          if (req.url.path.endsWith('/brokers')) {
            return http.Response(
              jsonEncode({
                'activeBroker': 'paytm',
                'token_expires_at': null,
                'masked_account_id': '******9876',
                'secondary_broker': 'NOT_CONFIGURED',
                'availableBrokers': [
                  {
                    'name': 'paytm',
                    'displayName': 'Paytm Money',
                    'connected': true,
                    'authenticated': true,
                    'health': 'ONLINE',
                    'token_expires_at': null,
                    'masked_account_id': '******9876',
                    'supports_funds': true,
                  },
                ],
              }),
              200,
            );
          }
          if (req.url.path.endsWith('/brokers/funds')) {
            return http.Response(
              jsonEncode({
                'status': 'OK',
                'available': true,
                'provider': 'PAYTM',
                'available_cash': 12500.5,
                'used_margin': 0.0,
                'available_margin': 12500.5,
                'buying_power': null,
                'currency': 'INR',
                'as_of': 1765350000.0,
              }),
              200,
            );
          }
          return http.Response(jsonEncode({'audit_logs': [], 'count': 0}), 200);
        });

        final orch = BrokerOrchestrator.testing(
          httpClient: client,
          headersProvider: (_) async => {'X-Api-Key': 'test'},
          baseUrlProvider: () => 'https://rahuulradar.duckdns.org/api/v1',
        );

        await tester.pumpWidget(
          MaterialApp(
            home: BrokerSettingsScreen(
              oauthService: _makeIdleOAuthService(),
              orchestrator: orch,
            ),
          ),
        );
        await tester.pumpAndSettle();

        expect(find.text('Live Funds (PAYTM • INR)'), findsOneWidget);
        expect(find.text('₹12500.50'), findsNWidgets(2));
        expect(find.text('₹0.00'), findsOneWidget);
        expect(find.text('--'), findsOneWidget);
        expect(find.text('******9876'), findsOneWidget);
        expect(find.text('Expiry Unavailable'), findsAtLeastNWidgets(1));
        expect(find.text('Not Configured'), findsOneWidget);
        expect(find.textContaining('10,00,000'), findsNothing);
      },
    );

    testWidgets('4. UNSUPPORTED displays no fabricated balances', (
      tester,
    ) async {
      final client = MockClient((req) async {
        if (req.url.path.endsWith('/brokers')) {
          return http.Response(
            jsonEncode({
              'activeBroker': 'angel',
              'token_expires_at': '2026-12-10T23:59:59Z',
              'masked_account_id': '****4321',
              'secondary_broker': 'NOT_CONFIGURED',
              'availableBrokers': [
                {
                  'name': 'angel',
                  'displayName': 'Angel One SmartAPI',
                  'connected': true,
                  'authenticated': true,
                  'health': 'ONLINE',
                  'token_expires_at': '2026-12-10T23:59:59Z',
                  'masked_account_id': '****4321',
                  'supports_funds': false,
                },
              ],
            }),
            200,
          );
        }
        if (req.url.path.endsWith('/brokers/funds')) {
          return http.Response(
            jsonEncode({
              'status': 'UNSUPPORTED',
              'available': false,
              'provider': 'ANGEL',
              'available_cash': null,
              'reason_code': 'UNSUPPORTED_BROKER_FUNDS',
              'message': "Active broker 'angel' does not support live funds.",
            }),
            200,
          );
        }
        return http.Response(jsonEncode({'audit_logs': [], 'count': 0}), 200);
      });

      final orch = BrokerOrchestrator.testing(
        httpClient: client,
        headersProvider: (_) async => {'X-Api-Key': 'test'},
        baseUrlProvider: () => 'https://rahuulradar.duckdns.org/api/v1',
      );

      await tester.pumpWidget(
        MaterialApp(
          home: BrokerSettingsScreen(
            oauthService: _makeIdleOAuthService(),
            orchestrator: orch,
          ),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.text('Live Funds Not Supported'), findsOneWidget);
      expect(find.text('2026-12-10T23:59:59Z'), findsOneWidget);
      expect(find.text('****4321'), findsOneWidget);
      expect(find.textContaining('100000'), findsNothing);
    });

    testWidgets('5. UNAUTHENTICATED displays authentication-required state', (
      tester,
    ) async {
      final client = MockClient((req) async {
        if (req.url.path.endsWith('/brokers/funds')) {
          return http.Response(
            jsonEncode({
              'status': 'UNAUTHENTICATED',
              'available': false,
              'provider': 'PAYTM',
              'reason_code': 'BROKER_UNAUTHENTICATED',
              'message': 'Active broker is not connected or authenticated.',
            }),
            200,
          );
        }
        return http.Response(
          jsonEncode({'availableBrokers': [], 'audit_logs': []}),
          200,
        );
      });

      final orch = BrokerOrchestrator.testing(
        httpClient: client,
        headersProvider: (_) async => {'X-Api-Key': 'test'},
        baseUrlProvider: () => 'https://rahuulradar.duckdns.org/api/v1',
      );

      await tester.pumpWidget(
        MaterialApp(
          home: BrokerSettingsScreen(
            oauthService: _makeIdleOAuthService(),
            orchestrator: orch,
          ),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.text('Broker Authentication Required'), findsOneWidget);
    });

    testWidgets(
      '6, 11-12. ERROR shows Retry, refresh updates funds, rebuilds do not duplicate API calls',
      (tester) async {
        int fundsCalls = 0;
        bool failFunds = true;

        final client = MockClient((req) async {
          if (req.url.path.endsWith('/brokers/funds')) {
            fundsCalls++;
            if (failFunds) {
              return http.Response('server error', 500);
            }
            return http.Response(
              jsonEncode({
                'status': 'OK',
                'available': true,
                'provider': 'PAYTM',
                'available_cash': 5000.0,
                'used_margin': 0.0,
                'available_margin': 5000.0,
                'buying_power': 5000.0,
                'currency': 'INR',
                'as_of': 1765350000.0,
              }),
              200,
            );
          }
          return http.Response(
            jsonEncode({'availableBrokers': [], 'audit_logs': []}),
            200,
          );
        });

        final orch = BrokerOrchestrator.testing(
          httpClient: client,
          headersProvider: (_) async => {'X-Api-Key': 'test'},
          baseUrlProvider: () => 'https://rahuulradar.duckdns.org/api/v1',
        );

        await tester.pumpWidget(
          MaterialApp(
            home: BrokerSettingsScreen(
              oauthService: _makeIdleOAuthService(),
              orchestrator: orch,
            ),
          ),
        );
        await tester.pumpAndSettle();

        expect(fundsCalls, 1);
        expect(find.text('Live Broker Funds Error'), findsOneWidget);
        expect(
          find.byKey(const Key('broker_funds_retry_button')),
          findsOneWidget,
        );

        // Trigger rebuild without refresh -> no duplicate API call
        await tester.pump();
        expect(fundsCalls, 1);

        // Retry succeeds and updates funds
        failFunds = false;
        await tester.tap(find.byKey(const Key('broker_funds_retry_button')));
        await tester.pumpAndSettle();

        expect(fundsCalls, 2);
        expect(find.text('Live Funds (PAYTM • INR)'), findsOneWidget);
        expect(find.text('₹5000.00'), findsNWidgets(3));
      },
    );
  });
}
