def reportStatus(String state, String buildLink) {
    withEnv(["SQL_STATE=$state", "SQL_BUILD_URL=$buildLink"]) {
        withCredentials([usernamePassword(credentialsId: 'erp-ci-reader', usernameVariable: 'GH_USER', passwordVariable: 'GH_PASSWORD')]) {
            return sh(returnStatus: true, script: 'docker run --rm -i -e ERP_SERVICE -e PR_NUMBER -e EXPECTED_SHA -e BASE_SHA -e SQL_STATE -e SQL_BUILD_URL -e GH_PASSWORD python:3.13-alpine python - < infra/ci/sql/report-sql-status.py')
        }
    }
}

pipeline {
    agent { label 'erp-ci-db' }
    options { disableConcurrentBuilds(); disableResume(); timeout(time: 60, unit: 'MINUTES'); skipDefaultCheckout(true) }
    parameters { booleanParam(name: 'CHECK_BASELINE', defaultValue: false, description: '구매 develop으로 DB 재기동 검사 자체를 검증') }
    triggers { cron('H/10 * * * *') }
    stages {
        stage('Find SQL changes') {
            steps {
                dir('infra') { checkout scm }
                script {
                    if (params.CHECK_BASELINE) {
                        dir('baseline') {
                            git branch: 'develop', credentialsId: 'erp-ci-reader', url: 'https://github.com/Hyundai-Autoever-4th-ERP/erp-procurement.git'
                            withEnv(['ERP_SERVICE=erp-procurement', 'CHECK_SQL_RESTART=true', 'BRANCH_NAME=develop']) {
                                sh 'sh ../infra/resources/erp/db-build.sh'
                            }
                        }
                    }
                }
                withCredentials([usernamePassword(credentialsId: 'erp-ci-reader', usernameVariable: 'GH_USER', passwordVariable: 'GH_PASSWORD')]) {
                    sh 'docker run --rm -i -e GH_PASSWORD python:3.13-alpine python - < infra/ci/sql/list-sql-prs.py > open-prs'
                }
            }
        }
        stage('Restart on the same database') {
            steps {
                script {
                    def failures = []
                    for (String row : readFile('open-prs').readLines()) {
                        def fields = row.tokenize()
                        def repo = fields[0], number = fields[1], sha = fields[2], base = fields[3]
                        def stamp = "upgrade-tested/$repo-$number-$sha-$base"
                        if (fileExists(stamp + '.reported')) { continue }
                        withEnv(["ERP_SERVICE=$repo", "PR_NUMBER=$number", "EXPECTED_SHA=$sha", "BASE_SHA=$base", "CHECK_SQL_RESTART=true", "BRANCH_NAME=pr"]) {
                            if (!fileExists(stamp)) {
                                reportStatus('pending', env.BUILD_URL)
                                try {
                                    dir('source') {
                                        deleteDir()
                                        checkout scmGit(branches: [[name: base]], userRemoteConfigs: [[credentialsId: 'erp-ci-reader', url: "https://github.com/Hyundai-Autoever-4th-ERP/${repo}.git"]])
                                        sh '''
                                            set -eu
                                            test "$(git rev-parse HEAD)" = "$BASE_SHA"
                                            git -c user.name=Jenkins -c user.email=ci@localhost merge --no-ff --no-edit "$EXPECTED_SHA"
                                            git merge-base --is-ancestor "$EXPECTED_SHA" HEAD
                                            SQL_UPGRADE_BASE="$BASE_SHA" sh ../infra/resources/erp/db-build.sh
                                        '''
                                    }
                                    writeFile file: stamp, text: env.BUILD_URL
                                } catch (org.jenkinsci.plugins.workflow.steps.FlowInterruptedException interrupted) {
                                    reportStatus('error', env.BUILD_URL)
                                    throw interrupted
                                } catch (Exception failure) {
                                    reportStatus('failure', env.BUILD_URL)
                                    failures.add("${repo}#${number}")
                                    echo "SQL restart failed for ${repo}#${number}: ${failure.message}"
                                    return
                                }
                            }
                            if (reportStatus('success', readFile(stamp).trim()) == 0) {
                                writeFile file: stamp + '.reported', text: 'published'
                            } else {
                                unstable("PR status pending for ${repo}#${number}")
                            }
                        }
                    }
                    if (failures) { error("SQL restart failed: ${failures.join(', ')}") }
                }
            }
        }
    }
}
