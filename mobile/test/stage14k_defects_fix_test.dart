import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/core/version/app_version_manager.dart';
import 'package:mobile/data/models/scan_result_model.dart';
import 'package:mobile/presentation/screens/scanner/widgets/scanner_inspector_dialog.dart';
import 'package:mobile/presentation/screens/sentinel/ai_sentinel_screen.dart';
import 'package:mobile/presentation/widgets/order_preview_modal.dart';

void main() {
  group('Stage-14K — Fix 1: AiSentinelScreen Empty State & No Fake Opportunities', () {
    testWidgets('Empty opportunities & mission show honest empty states without DIVISLAB/DIXON, Retry recovers', (tester) async {
      var calls = 0;
      final client = MockClient((_) async {
        calls++;
        if (calls == 1) {
          return http.Response(
            jsonEncode({
              'status': 'ok',
              'market_mood': {
                'overallMood': 'UNAVAILABLE',
                'confidencePct': 0.0,
                'indiaVix': null,
                'pcr': null,
                'fiiFlow': 'Unavailable',
                'diiFlow': 'Unavailable',
                'marketBreadth': 'Unavailable',
              },
              'ranked_opportunities': [],
              'daily_mission': [],
            }),
            200,
          );
        }
        return http.Response(
          jsonEncode({
            'status': 'ok',
            'market_mood': {
              'overallMood': 'BULLISH',
              'confidencePct': 86.0,
              'indiaVix': 14.0,
              'pcr': 1.1,
              'fiiFlow': '+500 Cr',
              'diiFlow': '+300 Cr',
              'marketBreadth': '1.8 : 1',
            },
            'ranked_opportunities': [
              {
                'symbol': 'TCS.NS',
                'company': 'TCS Ltd.',
                'sector': 'IT',
                'priorityScore': 88.0,
                'signal': 'BUY',
                'entryPrice': 4100.0,
                'stopLoss': 3980.0,
                'target1': 4250.0,
                'target2': 4350.0,
                'target3': 4500.0,
                'expectedReturnPct': 3.7,
                'recommendedQty': 24,
                'capitalRequired': 98400.0,
                'confidencePct': '88.0%',
                'holdingPeriod': '2 - 3 Days',
                'aiRationale': 'Verified live scanner breakout.',
              },
            ],
            'daily_mission': ['MORNING BRIEF: BULLISH regime active.'],
          }),
          200,
        );
      });

      await tester.pumpWidget(MaterialApp(home: AiSentinelScreen(httpClient: client)));
      await tester.pumpAndSettle();

      await tester.tap(find.text('Opportunities'));
      await tester.pumpAndSettle();
      expect(find.text('No Qualified Opportunities Right Now.'), findsOneWidget);
      expect(find.textContaining('DIVISLAB'), findsNothing);
      expect(find.textContaining('DIXON'), findsNothing);

      await tester.tap(find.text('Trade Plan'));
      await tester.pumpAndSettle();
      expect(find.text('No Prepared Trade Plan Available.'), findsOneWidget);

      await tester.tap(find.text('Mission'));
      await tester.pumpAndSettle();
      expect(find.text('No Daily Mission Briefing Available.'), findsOneWidget);

      await tester.tap(find.byIcon(Icons.refresh));
      await tester.pumpAndSettle();
      expect(find.text('MORNING BRIEF: BULLISH regime active.'), findsOneWidget);

      await tester.tap(find.text('Trade Plan'));
      await tester.pumpAndSettle();
      expect(find.text('Module 4 — Prepared Trade Plan: TCS.NS'), findsOneWidget);
      final btn = tester.widget<ElevatedButton>(
        find.widgetWithText(ElevatedButton, 'Manual Execution Unavailable (Read-Only)'),
      );
      expect(btn.onPressed, isNull);
    });
  });

  group('Stage-14K — Fix 2: ScannerInspectorDialog N/A vs Zero vs Valid Metrics', () {
    testWidgets('Missing/null indicators and scores show N/A instead of 50/55/25/45%', (tester) async {
      final item = ScanResultModel(
        symbol: 'INFY.NS',
        company: 'Infosys',
        sector: 'IT',
        signal: 'BUY',
        price: 1850.0,
        entry: 1850.0,
        stopLoss: 1800.0,
        target1: 1920.0,
        trend: 'BULLISH',
        volume: '1.8x',
        riskReward: '1:2.0',
        tradeGrade: 'A',
        riskGrade: 'LOW',
        timestamp: '2026-12-17T10:00:00Z',
        scores: {},
        indicators: {},
      );

      await tester.pumpWidget(
        MaterialApp(home: Scaffold(body: ScannerInspectorDialog(item: item))),
      );
      await tester.pumpAndSettle();

      expect(find.text('N/A'), findsWidgets);
      expect(find.text('50/100'), findsNothing);
      expect(find.text('55.0'), findsNothing);
      expect(find.text('25.0'), findsNothing);
      expect(find.text('45%'), findsNothing);
    });

    testWidgets('Legitimate zero and valid numeric indicators are preserved accurately', (tester) async {
      final item = ScanResultModel(
        symbol: 'TCS.NS',
        company: 'TCS',
        sector: 'IT',
        signal: 'BUY',
        price: 4100.0,
        trend: 'BULLISH',
        volume: '1.2x',
        riskReward: '1:2.0',
        tradeGrade: 'A',
        riskGrade: 'LOW',
        timestamp: '2026-12-17T10:00:00Z',
        rsScore: 0.0,
        scores: {'trend': 0, 'momentum': 82},
        indicators: {'rsi': 0.0, 'adx': 31.4, 'delivery_pct': 0},
      );

      await tester.pumpWidget(
        MaterialApp(home: Scaffold(body: ScannerInspectorDialog(item: item))),
      );
      await tester.pumpAndSettle();

      expect(find.text('0/100'), findsOneWidget);
      expect(find.text('82/100'), findsOneWidget);

      await tester.drag(find.byType(ListView), const Offset(0, -500));
      await tester.pumpAndSettle();

      expect(find.text('0.0'), findsWidgets);
      expect(find.text('31.4'), findsOneWidget);
      expect(find.text('0%'), findsOneWidget);
    });
  });

  group('Stage-14K — Fix 3: OrderPreviewModal Local Sandbox Labeling', () {
    testWidgets('Displays explicit local virtual sandbox label', (tester) async {
      final item = ScanResultModel(
        symbol: 'SBIN.NS',
        company: 'SBI',
        sector: 'BANKING',
        signal: 'BUY',
        price: 800.0,
        entry: 800.0,
        stopLoss: 776.0,
        target1: 840.0,
        confidence: 88.0,
        trend: 'BULLISH',
        volume: '1.5x',
        riskReward: '1:1.7',
        tradeGrade: 'A',
        riskGrade: 'LOW',
        timestamp: '2026-12-17T10:00:00Z',
      );

      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(body: SingleChildScrollView(child: OrderPreviewModal(item: item))),
        ),
      );
      await tester.pumpAndSettle();

      expect(
        find.text('PAPER TRADE — NOT A LIVE BROKER ORDER'),
        findsOneWidget,
      );
    });
  });

  group('Stage-14K — Fix 4: AppVersionManager Update URL Validation & Launch', () {
    test('parseValidReleaseUri accepts https/http and rejects empty/untrusted schemes', () {
      expect(AppVersionManager.parseValidReleaseUri('https://example.com/app.apk')?.host, 'example.com');
      expect(AppVersionManager.parseValidReleaseUri('http://127.0.0.1:8000/app.apk')?.host, '127.0.0.1');
      expect(AppVersionManager.parseValidReleaseUri(''), isNull);
      expect(AppVersionManager.parseValidReleaseUri('javascript:alert(1)'), isNull);
      expect(AppVersionManager.parseValidReleaseUri('file:///etc/passwd'), isNull);
      expect(AppVersionManager.parseValidReleaseUri('ftp://example.com/app.apk'), isNull);
    });

    testWidgets('Update Now launches valid https URL and handles invalid/failed launches honestly', (tester) async {
      Uri? launchedUri;
      const validModel = AppVersionModel(
        appName: 'RAHUUL_RADAR',
        currentVersion: '1.2.0',
        minimumSupportedVersion: '1.0.0',
        buildNumber: 120,
        releaseDate: '2026-12-17',
        updateAvailable: true,
        forceUpdate: false,
        releaseNotes: ['Bug fixes'],
        downloadUrlAndroid: 'https://rahuulradar.duckdns.org/releases/app.apk',
        downloadUrlIos: 'https://rahuulradar.duckdns.org/releases/ios',
      );

      await tester.pumpWidget(
        MaterialApp(
          home: Builder(
            builder: (context) => Scaffold(
              body: ElevatedButton(
                onPressed: () => AppVersionManager.instance.promptUpdateIfAvailable(
                  context,
                  validModel,
                  urlLauncher: (uri) async {
                    launchedUri = uri;
                    return true;
                  },
                ),
                child: const Text('Check'),
              ),
            ),
          ),
        ),
      );

      await tester.tap(find.text('Check'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Update Now'));
      await tester.pumpAndSettle();
      expect(launchedUri?.toString(), 'https://rahuulradar.duckdns.org/releases/app.apk');

      // Now test invalid URL handling
      const invalidModel = AppVersionModel(
        appName: 'RAHUUL_RADAR',
        currentVersion: '1.2.0',
        minimumSupportedVersion: '1.0.0',
        buildNumber: 120,
        releaseDate: '2026-12-17',
        updateAvailable: true,
        forceUpdate: true,
        releaseNotes: ['Critical'],
        downloadUrlAndroid: 'javascript:alert(1)',
        downloadUrlIos: '',
      );

      await tester.pumpWidget(
        MaterialApp(
          home: Builder(
            builder: (context) => Scaffold(
              body: ElevatedButton(
                onPressed: () => AppVersionManager.instance.promptUpdateIfAvailable(
                  context,
                  invalidModel,
                  urlLauncher: (_) async => true,
                ),
                child: const Text('CheckInvalid'),
              ),
            ),
          ),
        ),
      );

      await tester.tap(find.text('CheckInvalid'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Update Now'));
      await tester.pumpAndSettle();
      expect(find.text('Release download URL is unavailable or invalid.'), findsOneWidget);
      // Force update dialog stays open when launch fails/is invalid
      expect(find.text('Mandatory Update Required'), findsOneWidget);
    });
  });
}
