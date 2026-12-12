import 'dart:io';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:shared_preferences/shared_preferences.dart';
import 'package:mobile/core/network/api_config.dart';
import 'package:mobile/core/network/network_manager.dart';
import 'package:mobile/data/repositories/scanner_repository.dart';
import 'package:mobile/data/repositories/portfolio_repository.dart';
import 'package:mobile/data/repositories/journal_repository.dart';
import 'package:mobile/data/repositories/dashboard_repository.dart';
import 'helpers/offline_http_guard.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  HttpOverrides.global = RejectExternalHttpOverrides();

  setUpAll(() async {
    SharedPreferences.setMockInitialValues({});
    await ApiConfig.init();
    NetworkManager.instance.setEnvForTesting('Development');
    NetworkManager.instance.setActiveUrlForTesting('https://mock-backend.test');
    NetworkManager.instance.setCachedTradingKeyForTesting(
      'TEST_API_KEY_NOT_VALID_FOR_PRODUCTION',
    );
    debugPrint(
      '[RUN-AUDIT] Initialized Isolated ApiConfig. Active Base URL: ${ApiConfig.baseUrl}',
    );
  });

  tearDownAll(() {
    NetworkManager.instance.clearCachedTradingKey();
    NetworkManager.instance.setEnvForTesting('Production');
  });

  test('REAL RUNTIME NETWORK TEST: Repositories with Production Headers (Isolated Mock Transport)', () async {
    final recorded = <String>[];
    final client = buildDeterministicRepoMockClient(recordedRequests: recorded);

    await http.runWithClient(() async {
      // 1. Dashboard Health Check
      final dashboardRepo = DashboardRepository();
      final healthStatus = await dashboardRepo.checkServerHealth();
      expect(healthStatus, equals('ONLINE'));

      // 2. Scanner Repository
      final scannerRepo = ScannerRepository();
      final scanData = await scannerRepo.getSwingScans();
      expect(scanData.totalUniverse, greaterThan(0));
      expect(scanData.qualifiedResults.length, equals(1));

      // 3. Portfolio Repository
      final portfolioRepo = PortfolioRepository();
      final portfolioData = await portfolioRepo.getPortfolio();
      expect(portfolioData.summary.totalCapital, greaterThan(0));
      expect(portfolioData.openPositions.length, equals(1));

      // 4. Journal Repository
      final journalRepo = JournalRepository();
      final journalData = await journalRepo.getJournal();
      expect(journalData.trades.isNotEmpty, isTrue);
    }, () => client);

    expect(recorded, contains('GET /api/v1/health'));
    expect(recorded, contains('GET /api/v1/scanner/swing'));
    expect(recorded, contains('GET /api/v1/portfolio'));
    expect(recorded, contains('GET /api/v1/journal'));

    // 5. Realistic HTTP 401 handling preserved
    final unauthClient = buildDeterministicRepoMockClient(
      rejectPortfolioWith401: true,
    );
    await http.runWithClient(() async {
      final portfolioRepo = PortfolioRepository();
      expect(
        portfolioRepo.getPortfolio(),
        throwsA(
          predicate((e) => e.toString().contains('401')),
        ),
      );
    }, () => unauthClient);
  });
}
