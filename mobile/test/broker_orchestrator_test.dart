import 'dart:async';
import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/core/broker/paytm_oauth_service.dart';
import 'package:mobile/data/models/broker_connector_model.dart';
import 'package:mobile/data/repositories/broker_orchestrator.dart';
import 'package:mobile/presentation/screens/settings/broker_settings_screen.dart';

void main() {
  group('BrokerOrchestrator — Truthful Initial State', () {
    test(
      'has no fabricated CONNECTED/ONLINE/18ms/24h/Just Now or fake audit logs',
      () {
        final orch = BrokerOrchestrator.testing(
          httpClient: MockClient((_) async => http.Response('{}', 500)),
          headersProvider: (_) async => {'X-Api-Key': 'k'},
          baseUrlProvider: () => 'https://rahuulradar.duckdns.org/api/v1',
        );

        expect(orch.brokersState, BrokerDataFetchState.initial);
        expect(orch.auditLogsState, BrokerDataFetchState.initial);
        expect(orch.liveBrokers, isEmpty);
        expect(orch.getAuditLogs(), isEmpty);
        expect(orch.lastLatencyMs, isNull);

        final initialBrokers = orch.getAvailableBrokers();
        expect(initialBrokers, hasLength(1));
        expect(
          initialBrokers.first.status,
          BrokerConnectionStatus.disconnected,
        );
        expect(initialBrokers.first.isActive, isFalse);
        expect(initialBrokers.first.apiHealth, 'UNAVAILABLE');
        expect(initialBrokers.first.latencyMs, 0);
        expect(initialBrokers.first.tokenExpiry, 'Expiry Unavailable');
        expect(initialBrokers.first.lastSync, 'Unavailable');
      },
    );
  });

  group('BrokerOrchestrator — URL Normalization', () {
    test(
      'handles domain-only and /api/v1 base URLs without duplication',
      () async {
        for (final base in const [
          'https://rahuulradar.duckdns.org',
          'https://rahuulradar.duckdns.org/',
          'https://rahuulradar.duckdns.org/api/v1',
          'https://rahuulradar.duckdns.org/api/v1/',
        ]) {
          final seenUris = <Uri>[];
          final client = MockClient((req) async {
            seenUris.add(req.url);
            if (req.url.path.endsWith('/brokers')) {
              return http.Response(
                jsonEncode({
                  'status': 'ok',
                  'activeBroker': 'paytm',
                  'availableBrokers': [],
                }),
                200,
              );
            }
            return http.Response(
              jsonEncode({
                'audit_logs': [],
                'count': 0,
                'timestamp': 1700000000.0,
              }),
              200,
            );
          });

          final orch = BrokerOrchestrator.testing(
            httpClient: client,
            headersProvider: (_) async => {'X-Api-Key': 'test_key'},
            baseUrlProvider: () => base,
          );

          await orch.fetchBrokersStatus();
          await orch.fetchAuditLogs(limit: 25);

          expect(
            seenUris[0].toString(),
            'https://rahuulradar.duckdns.org/api/v1/brokers',
          );
          expect(
            seenUris[1].toString(),
            'https://rahuulradar.duckdns.org/api/v1/orders/audit-log?limit=25',
          );
        }
      },
    );
  });

  group('BrokerOrchestrator — Broker Status Parsing', () {
    test(
      'parses ONLINE, AUTH_REQUIRED, multiple brokers, and never infers auth from activeBroker',
      () async {
        final client = MockClient((req) async {
          expect(req.headers['X-Api-Key'], 'radar_key');
          return http.Response(
            jsonEncode({
              'status': 'ok',
              'activeBroker': 'dhan',
              'availableBrokers': [
                {
                  'name': 'paytm',
                  'displayName': 'Paytm Money (Primary)',
                  'connected': true,
                  'authenticated': true,
                  'supportedFeatures': ['Orders', 'Holdings'],
                  'health': 'ONLINE',
                  'lastRefresh': 1700000000.0,
                },
                {
                  'name': 'dhan',
                  'displayName': 'Dhan HQ API',
                  'connected': true,
                  'authenticated': false,
                  'supportedFeatures': ['Orders'],
                  'health': 'AUTH_REQUIRED',
                  'lastRefresh': 1700000010.0,
                },
                {
                  'name': 'zerodha',
                  'displayName': 'Zerodha Kite Connect',
                  'connected': false,
                  'authenticated': false,
                  'health': 'AUTH_REQUIRED',
                },
                {
                  'name': 'mystery_broker',
                  'displayName': null,
                  'connected': false,
                  'authenticated': false,
                  'health': null,
                  'lastRefresh': 'bad_number',
                },
              ],
            }),
            200,
          );
        });

        final orch = BrokerOrchestrator.testing(
          httpClient: client,
          headersProvider: (_) async => {'X-Api-Key': 'radar_key'},
          baseUrlProvider: () => 'https://rahuulradar.duckdns.org/api/v1',
        );

        await orch.fetchBrokersStatus();

        expect(orch.brokersState, BrokerDataFetchState.loaded);
        expect(orch.activeBrokerName, 'dhan');
        expect(orch.activeBroker, BrokerType.dhan);
        expect(orch.lastLatencyMs, isNotNull);

        final live = orch.liveBrokers;
        expect(live, hasLength(4));

        // Paytm: connected + authenticated -> ONLINE
        expect(live[0].connected, isTrue);
        expect(live[0].authenticated, isTrue);
        expect(live[0].health, 'ONLINE');
        expect(live[0].supportedFeatures, ['Orders', 'Holdings']);

        // Dhan is activeBroker, yet authenticated is false -> must NOT infer authenticated!
        expect(live[1].name, 'dhan');
        expect(live[1].connected, isTrue);
        expect(live[1].authenticated, isFalse);
        expect(live[1].health, 'AUTH_REQUIRED');

        // Zerodha: missing optional lastRefresh & supportedFeatures
        expect(live[2].lastRefresh, isNull);
        expect(live[2].supportedFeatures, isEmpty);

        // Unknown broker with null health & malformed lastRefresh
        expect(live[3].name, 'mystery_broker');
        expect(live[3].health, 'UNAVAILABLE');
        expect(live[3].lastRefresh, isNull);

        final models = orch.getAvailableBrokers();
        expect(models[0].status, BrokerConnectionStatus.connected);
        expect(models[0].isActive, isTrue);
        expect(models[1].isDefault, isTrue);
        expect(models[1].isActive, isFalse);
        expect(models[1].status, BrokerConnectionStatus.degraded);
        expect(models[1].tokenExpiry, 'Expiry Unavailable');
        expect(models[2].status, BrokerConnectionStatus.disconnected);
        expect(models[2].lastSync, 'Unavailable');
      },
    );

    test('handles empty availableBrokers list as empty state', () async {
      final client = MockClient((_) async {
        return http.Response(
          jsonEncode({
            'status': 'ok',
            'activeBroker': 'paytm',
            'availableBrokers': [],
          }),
          200,
        );
      });

      final orch = BrokerOrchestrator.testing(
        httpClient: client,
        headersProvider: (_) async => {'X-Api-Key': 'k'},
        baseUrlProvider: () => 'https://rahuulradar.duckdns.org',
      );

      await orch.fetchBrokersStatus();
      expect(orch.brokersState, BrokerDataFetchState.empty);
      expect(orch.liveBrokers, isEmpty);
    });
  });

  group('BrokerOrchestrator — Audit Log Parsing', () {
    test('parses audit_logs aliases, count, and timestamp', () async {
      final client = MockClient((_) async {
        return http.Response(
          jsonEncode({
            'audit_logs': [
              {
                'timestamp': '2026-11-28T10:00:00Z',
                'brokerName': 'Paytm',
                'action': 'CONNECT',
                'details': 'Session verified',
                'status': 'SUCCESS',
              },
              {'symbol': 'RELIANCE', 'event': 'RECONCILE', 'message': 'Synced'},
            ],
            'count': 2,
            'timestamp': 1700000500.5,
          }),
          200,
        );
      });

      final orch = BrokerOrchestrator.testing(
        httpClient: client,
        headersProvider: (_) async => {'X-Api-Key': 'k'},
        baseUrlProvider: () => 'https://rahuulradar.duckdns.org/api/v1',
      );

      await orch.fetchAuditLogs();
      expect(orch.auditLogsState, BrokerDataFetchState.loaded);
      expect(orch.auditLogsTimestamp, 1700000500.5);

      final logs = orch.getAuditLogs();
      expect(logs, hasLength(2));
      expect(logs[0].brokerName, 'Paytm');
      expect(logs[0].action, 'CONNECT');
      expect(logs[0].details, 'Session verified');
      expect(logs[0].status, 'SUCCESS');
      expect(logs[1].brokerName, 'RELIANCE');
      expect(logs[1].action, 'RECONCILE');
      expect(logs[1].details, 'Synced');
      expect(logs[1].status, 'UNKNOWN');
    });

    test('handles empty audit_logs without fabricating events', () async {
      final client = MockClient((_) async {
        return http.Response(
          jsonEncode({'audit_logs': [], 'count': 0, 'timestamp': 1700000000.0}),
          200,
        );
      });

      final orch = BrokerOrchestrator.testing(
        httpClient: client,
        headersProvider: (_) async => {'X-Api-Key': 'k'},
        baseUrlProvider: () => 'https://rahuulradar.duckdns.org/api/v1',
      );

      await orch.fetchAuditLogs();
      expect(orch.auditLogsState, BrokerDataFetchState.empty);
      expect(orch.getAuditLogs(), isEmpty);
    });
  });

  group('BrokerOrchestrator — HTTP & Network Error Handling', () {
    test(
      'handles 401, 403, 500, timeout, network error, invalid JSON, and empty base URL',
      () async {
        for (final code in [401, 403]) {
          final orch = BrokerOrchestrator.testing(
            httpClient: MockClient((_) async => http.Response('unauth', code)),
            headersProvider: (_) async => {},
            baseUrlProvider: () => 'https://rahuulradar.duckdns.org',
          );
          await orch.fetchBrokersStatus();
          expect(orch.brokersState, BrokerDataFetchState.authRequired);
          await orch.fetchAuditLogs();
          expect(orch.auditLogsState, BrokerDataFetchState.authRequired);
        }

        // 500
        final orch500 = BrokerOrchestrator.testing(
          httpClient: MockClient((_) async => http.Response('err', 500)),
          headersProvider: (_) async => {'X-Api-Key': 'k'},
          baseUrlProvider: () => 'https://rahuulradar.duckdns.org',
        );
        await orch500.fetchBrokersStatus();
        expect(orch500.brokersState, BrokerDataFetchState.error);
        await orch500.fetchAuditLogs();
        expect(orch500.auditLogsState, BrokerDataFetchState.error);

        // TimeoutException
        final orchTimeout = BrokerOrchestrator.testing(
          httpClient: MockClient((_) => throw TimeoutException('timeout')),
          headersProvider: (_) async => {'X-Api-Key': 'k'},
          baseUrlProvider: () => 'https://rahuulradar.duckdns.org',
        );
        await orchTimeout.fetchBrokersStatus();
        expect(orchTimeout.brokersState, BrokerDataFetchState.error);
        await orchTimeout.fetchAuditLogs();
        expect(orchTimeout.auditLogsState, BrokerDataFetchState.error);

        // Network exception
        final orchNet = BrokerOrchestrator.testing(
          httpClient: MockClient((_) => throw Exception('socket closed')),
          headersProvider: (_) async => {'X-Api-Key': 'k'},
          baseUrlProvider: () => 'https://rahuulradar.duckdns.org',
        );
        await orchNet.fetchBrokersStatus();
        expect(orchNet.brokersState, BrokerDataFetchState.error);
        await orchNet.fetchAuditLogs();
        expect(orchNet.auditLogsState, BrokerDataFetchState.error);

        // Invalid JSON
        final orchJson = BrokerOrchestrator.testing(
          httpClient: MockClient((_) async => http.Response('not-json{', 200)),
          headersProvider: (_) async => {'X-Api-Key': 'k'},
          baseUrlProvider: () => 'https://rahuulradar.duckdns.org',
        );
        await orchJson.fetchBrokersStatus();
        expect(orchJson.brokersState, BrokerDataFetchState.error);
        await orchJson.fetchAuditLogs();
        expect(orchJson.auditLogsState, BrokerDataFetchState.error);

        // Empty base URL
        final orchEmpty = BrokerOrchestrator.testing(
          httpClient: MockClient((_) async => http.Response('{}', 200)),
          headersProvider: (_) async => {'X-Api-Key': 'k'},
          baseUrlProvider: () => '   ',
        );
        await orchEmpty.fetchBrokersStatus();
        expect(orchEmpty.brokersState, BrokerDataFetchState.unavailable);
        await orchEmpty.fetchAuditLogs();
        expect(orchEmpty.auditLogsState, BrokerDataFetchState.unavailable);
      },
    );
  });

  group('BrokerSettingsScreen — Live Orchestrator UI', () {
    testWidgets(
      'renders truthful AUTH_REQUIRED, empty audit logs, and no fake preview values',
      (tester) async {
        final client = MockClient((req) async {
          if (req.url.path.endsWith('/brokers')) {
            return http.Response(
              jsonEncode({
                'status': 'ok',
                'activeBroker': 'paytm',
                'availableBrokers': [
                  {
                    'name': 'paytm',
                    'displayName': 'Paytm Money (Primary)',
                    'connected': false,
                    'authenticated': false,
                    'health': 'AUTH_REQUIRED',
                  },
                ],
              }),
              200,
            );
          }
          return http.Response(
            jsonEncode({
              'audit_logs': [],
              'count': 0,
              'timestamp': 1700000000.0,
            }),
            200,
          );
        });

        final orch = BrokerOrchestrator.testing(
          httpClient: client,
          headersProvider: (_) async => {'X-Api-Key': 'k'},
          baseUrlProvider: () => 'https://rahuulradar.duckdns.org/api/v1',
        );
        final oauth = PaytmOAuthService.testing(
          httpClient: client,
          urlLauncher: (_) async => true,
          headersProvider: (_) async => {'X-Api-Key': 'k'},
          baseUrlProvider: () => 'https://rahuulradar.duckdns.org/api/v1',
        );

        await tester.pumpWidget(
          MaterialApp(
            home: BrokerSettingsScreen(oauthService: oauth, orchestrator: orch),
          ),
        );
        await tester.pumpAndSettle();

        expect(find.text('AUTH REQUIRED'), findsOneWidget);
        expect(find.text('CONNECTED'), findsNothing);
        expect(find.text('Live Broker Funds: Unavailable'), findsOneWidget);
        expect(find.text('Not Configured'), findsOneWidget);
        expect(find.text('No broker audit events recorded.'), findsOneWidget);
        expect(find.textContaining('9,93,101.13'), findsNothing);
        expect(find.text('18 ms'), findsNothing);
        expect(find.text('24 Hours Remaining'), findsNothing);
        expect(find.text('Just Now'), findsNothing);
      },
    );

    testWidgets(
      'renders CONNECTED and live audit logs when backend confirms auth, and supports refresh',
      (tester) async {
        var brokerCalls = 0;
        final client = MockClient((req) async {
          if (req.url.path.endsWith('/brokers')) {
            brokerCalls++;
            return http.Response(
              jsonEncode({
                'status': 'ok',
                'activeBroker': 'paytm',
                'availableBrokers': [
                  {
                    'name': 'paytm',
                    'displayName': 'Paytm Money (Primary)',
                    'connected': true,
                    'authenticated': true,
                    'health': 'ONLINE',
                    'lastRefresh': 1700000000.0,
                  },
                ],
              }),
              200,
            );
          }
          return http.Response(
            jsonEncode({
              'audit_logs': [
                {
                  'timestamp': '2026-11-28T10:00:00Z',
                  'brokerName': 'Paytm',
                  'action': 'VERIFY',
                  'details': 'Session verified',
                  'status': 'SUCCESS',
                },
              ],
              'count': 1,
              'timestamp': 1700000000.0,
            }),
            200,
          );
        });

        final orch = BrokerOrchestrator.testing(
          httpClient: client,
          headersProvider: (_) async => {'X-Api-Key': 'k'},
          baseUrlProvider: () => 'https://rahuulradar.duckdns.org/api/v1',
        );
        final oauth = PaytmOAuthService.testing(
          httpClient: client,
          urlLauncher: (_) async => true,
          headersProvider: (_) async => {'X-Api-Key': 'k'},
          baseUrlProvider: () => 'https://rahuulradar.duckdns.org/api/v1',
        );

        await tester.pumpWidget(
          MaterialApp(
            home: BrokerSettingsScreen(oauthService: oauth, orchestrator: orch),
          ),
        );
        await tester.pumpAndSettle();

        expect(brokerCalls, 1);
        expect(find.text('CONNECTED'), findsOneWidget);
        expect(find.text('[VERIFY] Paytm'), findsOneWidget);
        expect(find.text('Session verified'), findsOneWidget);

        await tester.tap(find.byKey(const Key('broker_hub_refresh_button')));
        await tester.pumpAndSettle();
        expect(brokerCalls, 2);
      },
    );
  });

  group('MOBILE-BROKER-STAGE-02 — Funds & Extended Broker Contract', () {
    test(
      'BrokerFundsResponseModel keeps null as null, rejects bool/NaN, and preserves 0.0',
      () {
        final parsed = BrokerFundsResponseModel.fromJson({
          'status': 'OK',
          'available': true,
          'provider': 'PAYTM',
          'available_cash': 0,
          'used_margin': 0.0,
          'available_margin': true,
          'buying_power': null,
          'currency': 'INR',
        });

        expect(parsed.status, 'OK');
        expect(parsed.available, isTrue);
        expect(parsed.provider, 'PAYTM');
        expect(parsed.availableCash, 0.0);
        expect(parsed.usedMargin, 0.0);
        expect(parsed.availableMargin, isNull);
        expect(parsed.buyingPower, isNull);
      },
    );

    test(
      'fetchBrokerFunds handles OK, UNSUPPORTED, and UNAUTHENTICATED states',
      () async {
        final orchOk = BrokerOrchestrator.testing(
          httpClient: MockClient(
            (_) async => http.Response(
              jsonEncode({
                'status': 'OK',
                'available': true,
                'provider': 'PAYTM',
                'available_cash': 15000.0,
                'used_margin': 2500.0,
                'available_margin': 15000.0,
                'buying_power': null,
              }),
              200,
            ),
          ),
          headersProvider: (_) async => {'X-Api-Key': 'k'},
          baseUrlProvider: () => 'https://rahuulradar.duckdns.org/api/v1',
        );
        await orchOk.fetchBrokerFunds();
        expect(orchOk.fundsState, BrokerDataFetchState.loaded);
        expect(orchOk.fundsResponse?.availableCash, 15000.0);
        expect(orchOk.fundsResponse?.buyingPower, isNull);

        final orchUnsupported = BrokerOrchestrator.testing(
          httpClient: MockClient(
            (_) async => http.Response(
              jsonEncode({
                'status': 'UNSUPPORTED',
                'available': false,
                'provider': 'ANGEL',
                'available_cash': null,
                'reason_code': 'UNSUPPORTED_BROKER_FUNDS',
                'message': 'Unsupported',
              }),
              200,
            ),
          ),
          headersProvider: (_) async => {'X-Api-Key': 'k'},
          baseUrlProvider: () => 'https://rahuulradar.duckdns.org/api/v1',
        );
        await orchUnsupported.fetchBrokerFunds();
        expect(orchUnsupported.fundsState, BrokerDataFetchState.unavailable);
        expect(orchUnsupported.fundsResponse?.available, isFalse);

        final orchUnauth = BrokerOrchestrator.testing(
          httpClient: MockClient(
            (_) async => http.Response(
              jsonEncode({
                'status': 'UNAUTHENTICATED',
                'available': false,
                'provider': 'PAYTM',
                'reason_code': 'BROKER_UNAUTHENTICATED',
              }),
              200,
            ),
          ),
          headersProvider: (_) async => {'X-Api-Key': 'k'},
          baseUrlProvider: () => 'https://rahuulradar.duckdns.org/api/v1',
        );
        await orchUnauth.fetchBrokerFunds();
        expect(orchUnauth.fundsState, BrokerDataFetchState.authRequired);
      },
    );

    test(
      'fetchBrokersStatus parses token_expires_at, masked_account_id, and NOT_CONFIGURED secondary_broker',
      () async {
        final orch = BrokerOrchestrator.testing(
          httpClient: MockClient(
            (_) async => http.Response(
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
            ),
          ),
          headersProvider: (_) async => {'X-Api-Key': 'k'},
          baseUrlProvider: () => 'https://rahuulradar.duckdns.org/api/v1',
        );

        await orch.fetchBrokersStatus();
        expect(orch.activeMaskedAccountId, '******9876');
        expect(orch.activeTokenExpiresAt, isNull);
        expect(orch.secondaryBroker, isNull);
        expect(orch.secondaryBrokerStatus, 'NOT_CONFIGURED');
        expect(
          orch.getAvailableBrokers().first.tokenExpiry,
          'Expiry Unavailable',
        );
      },
    );
  });
}
