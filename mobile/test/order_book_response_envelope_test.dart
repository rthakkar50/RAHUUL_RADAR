import 'dart:convert';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/core/network/api_config.dart';
import 'package:mobile/data/models/order_model.dart';
import 'package:mobile/data/repositories/order_repository.dart';

void main() {
  group('MOBILE-SCANNER-04A — OrderBookResponseModel Envelope Parsing', () {
    test(
      '1. Parses connected broker with multiple orders and execution telemetry',
      () {
        final res = OrderBookResponseModel.fromJson({
          'orders': [
            {
              'order_id': 'ORD-101',
              'symbol': 'RELIANCE.NS',
              'action': 'BUY',
              'quantity': 10,
              'order_type': 'LIMIT',
              'price': 2500.0,
              'trigger_price': 0.0,
              'status': 'PARTIALLY_FILLED',
              'timestamp': '2026-12-01T10:00:00',
              'filled_qty': 4,
              'pending_qty': 6,
              'average_price': 2499.5,
              'raw_status': 'PARTIAL',
            },
            {
              'order_id': 'ORD-102',
              'symbol': 'TCS.NS',
              'action': 'SELL',
              'quantity': 5,
              'order_type': 'MARKET',
              'price': 0.0,
              'trigger_price': 0.0,
              'status': 'COMPLETE',
              'timestamp': '2026-12-01T10:05:00',
              'filled_qty': 5,
              'pending_qty': 0,
            },
          ],
          'broker_connected': true,
          'status': 'OK',
          'provider_health': 'HEALTHY',
          'message': 'Order book synced',
        });

        expect(res.brokerConnected, isTrue);
        expect(res.isConnected, isTrue);
        expect(res.isDisconnected, isFalse);
        expect(res.isConnectionUnknown, isFalse);
        expect(res.isHealthyConnected, isTrue);
        expect(res.status, equals('OK'));
        expect(res.providerHealth, equals('HEALTHY'));
        expect(res.message, equals('Order book synced'));
        expect(res.orders.length, equals(2));

        expect(res.orders[0].status, equals('PARTIALLY_FILLED'));
        expect(res.orders[0].quantity, equals(10));
        expect(res.orders[0].filledQty, equals(4));
        expect(res.orders[0].pendingQty, equals(6));
        expect(res.orders[0].rawStatus, equals('PARTIAL'));

        expect(res.orders[1].status, equals('COMPLETE'));
        expect(res.orders[1].quantity, equals(5));
        expect(res.orders[1].filledQty, equals(5));
        expect(res.orders[1].pendingQty, equals(0));
      },
    );

    test(
      '2. Connected broker with empty orders is distinguishable from disconnected empty',
      () {
        final connectedEmpty = OrderBookResponseModel.fromJson({
          'orders': [],
          'broker_connected': true,
          'status': 'OK',
          'provider_health': 'HEALTHY',
        });

        final disconnectedEmpty = OrderBookResponseModel.fromJson({
          'orders': [],
          'broker_connected': false,
          'status': 'BROKER_UNCONFIGURED',
          'provider_health': 'DEGRADED',
          'message': 'Missing required credentials',
        });

        expect(connectedEmpty.isHealthyConnected, isTrue);
        expect(connectedEmpty.orders, isEmpty);

        expect(disconnectedEmpty.isHealthyConnected, isFalse);
        expect(disconnectedEmpty.isDisconnected, isTrue);
        expect(disconnectedEmpty.orders, isEmpty);
      },
    );

    test('3. Preserves BROKER_UNCONFIGURED envelope', () {
      final res = OrderBookResponseModel.fromJson({
        'orders': [],
        'broker_connected': false,
        'status': 'BROKER_UNCONFIGURED',
        'message': 'PaytmBroker is unavailable or unconfigured',
        'provider_health': 'DEGRADED',
      });

      expect(res.brokerConnected, isFalse);
      expect(res.status, equals('BROKER_UNCONFIGURED'));
      expect(res.providerHealth, equals('DEGRADED'));
      expect(res.message, equals('PaytmBroker is unavailable or unconfigured'));
      expect(res.orders, isEmpty);
    });

    test('4. Preserves BROKER_AUTH_ERROR envelope', () {
      final res = OrderBookResponseModel.fromJson({
        'orders': [],
        'broker_connected': false,
        'status': 'BROKER_AUTH_ERROR',
        'message': 'Session token expired',
        'provider_health': 'DEGRADED',
      });

      expect(res.brokerConnected, isFalse);
      expect(res.status, equals('BROKER_AUTH_ERROR'));
      expect(res.providerHealth, equals('DEGRADED'));
      expect(res.message, equals('Session token expired'));
    });

    test('5 & 6. Preserves BROKER_ERROR and provider_health: DEGRADED', () {
      final res = OrderBookResponseModel.fromJson({
        'orders': [],
        'broker_connected': false,
        'status': 'BROKER_ERROR',
        'provider_health': 'DEGRADED',
        'message': 'Upstream timeout',
      });

      expect(res.brokerConnected, isFalse);
      expect(res.status, equals('BROKER_ERROR'));
      expect(res.providerHealth, equals('DEGRADED'));
      expect(res.message, equals('Upstream timeout'));
    });

    test(
      '7 & 8. Missing broker_connected and null metadata remain unknown (never inferred true)',
      () {
        final missingConnected = OrderBookResponseModel.fromJson({
          'orders': [],
          'status': 'OK',
        });
        expect(missingConnected.brokerConnected, isNull);
        expect(missingConnected.isConnectionUnknown, isTrue);
        expect(missingConnected.isConnected, isFalse);
        expect(missingConnected.isHealthyConnected, isFalse);

        final nullMetadata = OrderBookResponseModel.fromJson({
          'orders': [],
          'broker_connected': null,
          'status': null,
          'provider_health': null,
          'message': null,
        });
        expect(nullMetadata.brokerConnected, isNull);
        expect(nullMetadata.status, isNull);
        expect(nullMetadata.providerHealth, isNull);
        expect(nullMetadata.message, isNull);
        expect(nullMetadata.isHealthyConnected, isFalse);
      },
    );

    test(
      '9. Missing orders defaults to empty list without fabricating healthy connection',
      () {
        final res = OrderBookResponseModel.fromJson({});
        expect(res.orders, isEmpty);
        expect(res.brokerConnected, isNull);
        expect(res.status, isNull);
        expect(res.isHealthyConnected, isFalse);
      },
    );

    test('10. Malformed orders payload throws FormatException', () {
      expect(
        () => OrderBookResponseModel.fromJson({'orders': 'not-a-list'}),
        throwsFormatException,
      );
      expect(
        () => OrderBookResponseModel.fromJson({
          'orders': ['not-an-object'],
        }),
        throwsFormatException,
      );
    });

    test('11. Preserves unknown status string without inventing values', () {
      final res = OrderBookResponseModel.fromJson({
        'orders': [],
        'broker_connected': false,
        'status': 'CUSTOM_GATEWAY_HOLD',
      });

      expect(res.status, equals('CUSTOM_GATEWAY_HOLD'));
      expect(res.isHealthyConnected, isFalse);
    });
  });

  group('MOBILE-SCANNER-04A — OrderRepository.fetchOrderBookWithStatus', () {
    test(
      'Uses exact /orders/book endpoint, defaultHeaders, and single HTTP request',
      () async {
        var callCount = 0;
        late Uri capturedUri;
        late Map<String, String> capturedHeaders;

        final repo = OrderRepository(
          client: MockClient((req) async {
            callCount++;
            capturedUri = req.url;
            capturedHeaders = req.headers;
            return http.Response(
              jsonEncode({
                'orders': [
                  {
                    'order_id': 'ORD-1',
                    'symbol': 'INFY.NS',
                    'action': 'BUY',
                    'quantity': 5,
                    'order_type': 'LIMIT',
                    'price': 1500.0,
                    'trigger_price': 0.0,
                    'status': 'OPEN',
                    'timestamp': '2026-12-01T10:00:00',
                    'filled_qty': 0,
                    'pending_qty': 5,
                  },
                ],
                'broker_connected': true,
                'status': 'OK',
                'provider_health': 'HEALTHY',
              }),
              200,
            );
          }),
        );

        final result = await repo.fetchOrderBookWithStatus();

        expect(callCount, equals(1));
        expect(
          capturedUri.toString(),
          equals('${ApiConfig.baseUrl}/orders/book'),
        );
        final expectedHeaders = ApiConfig.defaultHeaders();
        for (final entry in expectedHeaders.entries) {
          expect(capturedHeaders[entry.key], equals(entry.value));
        }
        expect(result.isHealthyConnected, isTrue);
        expect(result.providerHealth, equals('HEALTHY'));
        expect(result.orders.length, equals(1));
        expect(result.orders.first.symbol, equals('INFY.NS'));
        expect(result.orders.first.pendingQty, equals(5));
      },
    );

    test(
      'Disconnected response retains status, message, and DEGRADED providerHealth',
      () async {
        final repo = OrderRepository(
          client: MockClient((req) async {
            return http.Response(
              jsonEncode({
                'orders': [],
                'broker_connected': false,
                'status': 'BROKER_AUTH_ERROR',
                'message': 'Token expired',
                'provider_health': 'DEGRADED',
              }),
              200,
            );
          }),
        );

        final result = await repo.fetchOrderBookWithStatus();

        expect(result.brokerConnected, isFalse);
        expect(result.status, equals('BROKER_AUTH_ERROR'));
        expect(result.message, equals('Token expired'));
        expect(result.providerHealth, equals('DEGRADED'));
        expect(result.orders, isEmpty);
      },
    );

    test(
      'HTTP/network errors throw instead of returning connected-empty result',
      () async {
        final httpErrRepo = OrderRepository(
          client: MockClient(
            (req) async => http.Response('{"detail":"down"}', 503),
          ),
        );
        await expectLater(
          httpErrRepo.fetchOrderBookWithStatus(),
          throwsException,
        );

        final malformedRepo = OrderRepository(
          client: MockClient((req) async => http.Response('not-json', 200)),
        );
        await expectLater(
          malformedRepo.fetchOrderBookWithStatus(),
          throwsFormatException,
        );
      },
    );

    test(
      'Legacy fetchOrderBook() preserves List<OrderBookItemModel> signature and return value',
      () async {
        final repo = OrderRepository(
          client: MockClient((req) async {
            return http.Response(
              jsonEncode({
                'orders': [
                  {
                    'order_id': 'ORD-9',
                    'symbol': 'SBIN.NS',
                    'action': 'SELL',
                    'quantity': 12,
                    'order_type': 'MARKET',
                    'price': 0.0,
                    'trigger_price': 0.0,
                    'status': 'PENDING',
                    'timestamp': '2026-12-01T10:15:00',
                  },
                ],
                'broker_connected': true,
                'status': 'OK',
              }),
              200,
            );
          }),
        );

        final Future<List<OrderBookItemModel>> futureList = repo
            .fetchOrderBook();
        final items = await futureList;
        expect(items.length, equals(1));
        expect(items.first.symbol, equals('SBIN.NS'));
        expect(items.first.status, equals('PENDING'));
      },
    );
  });
}
