import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/data/models/scan_result_model.dart';
import 'package:mobile/data/repositories/price_alert_repository.dart';
import 'package:mobile/data/repositories/stock_news_repository.dart';
import 'package:mobile/presentation/screens/stock_detail/stock_detail_screen.dart';

ScanResultModel _testStock() {
  return ScanResultModel.fromJson({
    'symbol': 'TATAPOWER.NS',
    'company': 'TATAPOWER',
    'sector': 'Energy',
    'signal': 'BUY',
    'confidence': 85.0,
    'score': 78.0,
    'ltp': 410.0,
    'entry': 410.0,
    'stop_loss': 395.0,
    'target': 440.0,
  });
}

void main() {
  test('PriceAlertRepository creates, lists, and deletes alerts', () async {
    final client = MockClient((req) async {
      if (req.method == 'POST' && req.url.path.endsWith('/price-alerts')) {
        return http.Response(
          json.encode({
            'status': 'ok',
            'alert': {
              'id': 'pa_123',
              'symbol': 'TATAPOWER.NS',
              'condition': 'ABOVE',
              'target_price': 420.0,
              'notify_telegram': true,
              'status': 'ACTIVE',
            },
          }),
          200,
        );
      }
      if (req.method == 'GET' && req.url.path.endsWith('/price-alerts')) {
        return http.Response(
          json.encode({
            'status': 'ok',
            'alerts': [
              {
                'id': 'pa_123',
                'symbol': 'TATAPOWER.NS',
                'condition': 'ABOVE',
                'target_price': 420.0,
                'notify_telegram': true,
                'status': 'ACTIVE',
              },
            ],
          }),
          200,
        );
      }
      if (req.method == 'DELETE' && req.url.path.endsWith('/price-alerts/pa_123')) {
        return http.Response(json.encode({'status': 'ok', 'deleted': true}), 200);
      }
      return http.Response('Not found', 404);
    });

    final repo = PriceAlertRepository();
    final created = await repo.createAlert(
      symbol: 'TATAPOWER.NS',
      condition: 'ABOVE',
      targetPrice: 420.0,
      client: client,
      baseUrl: 'http://127.0.0.1:8000/api/v1',
    );
    expect(created.id, 'pa_123');
    expect(created.notifyTelegram, isTrue);

    final list = await repo.fetchAlerts(
      symbol: 'TATAPOWER.NS',
      client: client,
      baseUrl: 'http://127.0.0.1:8000/api/v1',
    );
    expect(list.length, 1);

    final deleted = await repo.deleteAlert(
      'pa_123',
      client: client,
      baseUrl: 'http://127.0.0.1:8000/api/v1',
    );
    expect(deleted, isTrue);
  });

  test('StockNewsRepository parses news articles', () async {
    final client = MockClient((req) async {
      return http.Response(
        json.encode({
          'status': 'ok',
          'news': [
            {
              'title': 'Tata Power Q3 Results Update',
              'publisher': 'Economic Times',
              'link': 'https://example.com',
              'published_at': '2026-12-17',
            }
          ],
        }),
        200,
      );
    });

    final items = await StockNewsRepository().fetchStockNews(
      'TATAPOWER.NS',
      client: client,
      baseUrl: 'http://127.0.0.1:8000/api/v1',
    );
    expect(items.length, 1);
    expect(items.first.title, 'Tata Power Q3 Results Update');
    expect(items.first.publisher, 'Economic Times');
  });

  testWidgets('StockDetailScreen renders Stock News and enables Share when wired', (
    tester,
  ) async {
    await tester.pumpWidget(
      MaterialApp(
        home: StockDetailScreen(
          result: _testStock(),
          enableShare: true,
          stockNewsLoader: (_) async => const [
            StockNewsArticle(
              title: 'Tata Power Solar Expansion',
              publisher: 'Reuters',
              link: '',
              publishedAt: '',
            ),
          ],
        ),
      ),
    );
    await tester.pumpAndSettle();

    await tester.scrollUntilVisible(
      find.text('Tata Power Solar Expansion'),
      300.0,
      scrollable: find.byType(Scrollable).first,
    );
    expect(find.text('Tata Power Solar Expansion'), findsOneWidget);
    expect(find.text('Reuters'), findsOneWidget);

    final shareBtn = tester.widget<IconButton>(
      find.widgetWithIcon(IconButton, Icons.share),
    );
    expect(shareBtn.onPressed, isNotNull);
  });
}
