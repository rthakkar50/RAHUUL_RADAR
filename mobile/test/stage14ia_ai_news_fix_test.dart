import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/presentation/screens/news/ai_news_screen.dart';

void main() {
  const provenanceTitle = 'RAHUUL_RADAR-GENERATED MARKET COMMENTARY';
  const provenanceDesc =
      'Insights generated from RAHUUL_RADAR market overview and scanner data. These are not independently sourced external news headlines.';

  group('Stage-14I-A — AI News Empty State & Provenance Tests', () {
    testWidgets('1, 10, 11, 12. Valid 200 renders commentary, preserves source, replaces BREAKING, shows provenance on all tabs', (tester) async {
      final client = MockClient((req) async {
        expect(req.url.path, '/api/v1/news');
        return http.Response(
          jsonEncode({
            'status': 'ok',
            'news': [
              {
                'id': 'NEWS-SCANNER-INFY.NS',
                'title': 'AI Scanner Signals Volume Breakout in INFY.NS',
                'source': 'RAHUUL_RADAR Market Engine',
                'timeAgo': 'Just now',
                'category': 'BREAKING',
                'sentiment': 'VERY BULLISH',
                'confidencePct': 91.5,
                'affectedSymbol': 'INFY.NS',
                'sector': 'IT',
                'summary': 'Scanner confirmed 91.5% confidence breakout.',
                'tradingImpact': 'POSITIVE',
                'suggestedAction': 'BUY SWING',
              },
            ],
            'count': 1,
          }),
          200,
        );
      });

      await tester.pumpWidget(MaterialApp(home: AiNewsScreen(httpClient: client)));
      await tester.pumpAndSettle();

      expect(find.text(provenanceTitle), findsOneWidget);
      expect(find.text(provenanceDesc), findsOneWidget);
      expect(find.text('AI Scanner Signals Volume Breakout in INFY.NS'), findsOneWidget);
      expect(find.text('Source: RAHUUL_RADAR Market Engine • Stock: INFY.NS'), findsOneWidget);
      expect(find.text('RADAR COMMENTARY'), findsOneWidget);
      expect(find.text('BREAKING'), findsNothing);

      await tester.tap(find.text('Portfolio Impact'));
      await tester.pumpAndSettle();
      expect(find.text(provenanceTitle), findsOneWidget);
      expect(find.text('Affected Symbol: INFY.NS'), findsOneWidget);

      await tester.tap(find.text('Sentiment Heatmap'));
      await tester.pumpAndSettle();
      expect(find.text(provenanceTitle), findsOneWidget);
      expect(find.text('RADAR COMMENTARY (1 items)'), findsOneWidget);
      expect(find.textContaining('BREAKING'), findsNothing);
    });

    testWidgets('2, 8, 9. Empty 200 news: [] shows honest empty state without DIVISLAB/RELIANCE or fake publishers', (tester) async {
      final client = MockClient((_) async {
        return http.Response(jsonEncode({'status': 'ok', 'news': [], 'count': 0}), 200);
      });

      await tester.pumpWidget(MaterialApp(home: AiNewsScreen(httpClient: client)));
      await tester.pumpAndSettle();

      expect(find.text(provenanceTitle), findsOneWidget);
      expect(find.text('No Market Commentary Available Right Now.'), findsOneWidget);
      expect(find.textContaining('DIVISLAB'), findsNothing);
      expect(find.textContaining('RELIANCE'), findsNothing);
      expect(find.textContaining('CNBC-TV18'), findsNothing);
      expect(find.textContaining('Economic Times'), findsNothing);

      await tester.tap(find.text('Portfolio Impact'));
      await tester.pumpAndSettle();
      expect(find.text(provenanceTitle), findsOneWidget);
      expect(find.text('No Market Commentary Available Right Now.'), findsOneWidget);

      await tester.tap(find.text('Sentiment Heatmap'));
      await tester.pumpAndSettle();
      expect(find.text(provenanceTitle), findsOneWidget);
      expect(find.text('No Market Commentary Available Right Now.'), findsOneWidget);
    });

    testWidgets('3. Missing news field renders honest empty state without fake headlines', (tester) async {
      final client = MockClient((_) async {
        return http.Response(jsonEncode({'status': 'ok'}), 200);
      });

      await tester.pumpWidget(MaterialApp(home: AiNewsScreen(httpClient: client)));
      await tester.pumpAndSettle();

      expect(find.text('No Market Commentary Available Right Now.'), findsOneWidget);
      expect(find.textContaining('DIVISLAB'), findsNothing);
    });

    testWidgets('4. Missing optional news fields use safe defaults without BREAKING', (tester) async {
      final client = MockClient((_) async {
        return http.Response(
          jsonEncode({
            'status': 'ok',
            'news': [
              {'id': 'MIN-1', 'title': 'Minimal Commentary Item'},
            ],
          }),
          200,
        );
      });

      await tester.pumpWidget(MaterialApp(home: AiNewsScreen(httpClient: client)));
      await tester.pumpAndSettle();

      expect(find.text('Minimal Commentary Item'), findsOneWidget);
      expect(find.text('Source: RAHUUL_RADAR Market Engine • Stock: NIFTY50'), findsOneWidget);
      expect(find.text('RADAR COMMENTARY'), findsOneWidget);
      expect(find.text('BREAKING'), findsNothing);
    });

    testWidgets('5, 7. HTTP 403 error displays auth message and Retry recovers to valid commentary', (tester) async {
      var calls = 0;
      final client = MockClient((_) async {
        calls++;
        if (calls == 1) {
          return http.Response(jsonEncode({'detail': 'Forbidden'}), 403);
        }
        return http.Response(
          jsonEncode({
            'status': 'ok',
            'news': [
              {
                'id': 'REC-1',
                'title': 'Recovered Market Commentary',
                'source': 'RAHUUL_RADAR Market Sentinel',
              },
            ],
          }),
          200,
        );
      });

      await tester.pumpWidget(MaterialApp(home: AiNewsScreen(httpClient: client)));
      await tester.pumpAndSettle();

      expect(find.textContaining('HTTP 403'), findsOneWidget);
      await tester.tap(find.text('Retry'));
      await tester.pumpAndSettle();

      expect(find.text('Recovered Market Commentary'), findsOneWidget);
      expect(find.text(provenanceTitle), findsOneWidget);
    });

    testWidgets('6, 7. HTTP 500 error displays server error and Retry recovers', (tester) async {
      var calls = 0;
      final client = MockClient((_) async {
        calls++;
        if (calls == 1) {
          return http.Response(jsonEncode({'detail': 'Server Error'}), 500);
        }
        return http.Response(jsonEncode({'status': 'ok', 'news': [], 'count': 0}), 200);
      });

      await tester.pumpWidget(MaterialApp(home: AiNewsScreen(httpClient: client)));
      await tester.pumpAndSettle();

      expect(find.textContaining('HTTP 500'), findsOneWidget);
      await tester.tap(find.text('Retry'));
      await tester.pumpAndSettle();

      expect(find.text('No Market Commentary Available Right Now.'), findsOneWidget);
    });
  });
}
