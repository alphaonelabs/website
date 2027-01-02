# Alpha One Labs - Google Summer of Code 2027

Welcome to the Alpha One Labs Google Summer of Code (GSoC) 2027 page! This repository hosts our GSoC information page, designed to help students learn about and participate in our open-source projects.

## 🌐 Live Page

Visit our GSoC page at: [https://gsoc.alphaonelabs.com/](https://gsoc.alphaonelabs.com/)

## 📖 About

This is a static site hosted on Cloudflare Workers that provides comprehensive information about Alpha One Labs' participation in Google Summer of Code 2027, including:

- **Top Contributors Leaderboard**: Recognizing our most active contributors
- **Essential Tips**: Key strategies for GSoC success
- **Getting Started Guide**: Step-by-step instructions for new contributors
- **Timeline**: Important dates and milestones for GSoC 2027
- **FAQs**: Common questions and answers

## 🚀 Quick Start

The site uses vanilla HTML, page-specific CSS, and the [shared Alpha One Labs brand stylesheet](https://design.alphaonelabs.com/brand.css).

### Deployment

The site deploys to Cloudflare Workers as static assets. The configuration is in
[wrangler.toml](wrangler.toml). The [Deploy sites workflow](../.github/workflows/deploy-sites.yml)
deploys changes to this directory on the main branch. The
[GSoC leaderboard workflow](../.github/workflows/gsoc-leaderboard.yml) rebuilds
the ideas and leaderboard, then deploys the site every six hours and on manual runs.

### Local Development

To view the site locally, simply open `index.html` in your web browser:

```bash
# Clone the repository
git clone https://github.com/alphaonelabs/website.git
cd website/gsoc

# Open in browser (macOS)
open index.html

# Open in browser (Linux)
xdg-open index.html

# Open in browser (Windows)
start index.html
```

Alternatively, use a local server:

```bash
# Using Python 3
python3 -m http.server 8000

# Using Node.js (with http-server)
npx http-server

# Then visit http://localhost:8000
```

### Regenerating the Leaderboard

From the `gsoc` directory, run:

```bash
python scripts/generate_leaderboard.py
```

Set `GITHUB_TOKEN` in your environment before running the generator to authenticate GitHub API requests. Unauthenticated requests can hit GitHub's rate limits.
The generator also reads [data/legacy-merges.json](data/legacy-merges.json) for historical merged PR counts that GitHub Search cannot recover.

### Updating Project Ideas

Edit the [current ideas](ideas/2027.md) in Markdown. When adding a new year,
create and stage `ideas/<year>.md` with `git add`, then update `CURRENT` and `ARCHIVE` in
[scripts/build_ideas.py](scripts/build_ideas.py). From the `gsoc`
directory, rebuild `ideas.html` with:

```bash
python -m pip install markdown
python scripts/build_ideas.py
```

## 🧪 Testing

Run the leaderboard scoring unit tests from the `gsoc` directory:

```bash
python -m pytest -q
```

The tests use no network calls.

## 🛠️ Technology Stack

- **HTML5**: Semantic markup
- **CSS**: Shared brand stylesheet and page-specific styles
- **Cloudflare Workers**: Static asset hosting

## 📝 Contributing

We welcome contributions! If you'd like to improve this page:

1. Fork this repository
2. Create a new branch (`git checkout -b feature/improvement`)
3. Make your changes to the relevant source files
4. Test your changes locally
5. Stage changed and newly created source files with `git add`.
6. Commit your changes (`git commit -m 'Add some improvement'`).
7. Push to the branch (`git push origin feature/improvement`).
8. Create a pull request.

For major changes to the GSoC page content or structure, please open an issue first to discuss what you would like to change.

## 🔗 Related Links

- [Alpha One Labs Educational Website](https://github.com/alphaonelabs/website) - Our main project repository
- [GSoC 2027 Official Website](https://summerofcode.withgoogle.com/) - Google Summer of Code program information
- [Join our Slack Community](https://t.co/Uskb6jkZKz) - Connect with mentors and contributors

## 📄 License

This project is licensed under the GNU Affero General Public License v3.0 - see the [LICENSE](LICENSE) file for details.

## 🤝 Support

If you have questions or need help:

- Join our [Slack community](https://t.co/Uskb6jkZKz)
- Open an issue in this repository
- Check out our [main repository](https://github.com/alphaonelabs/website)

---

Made with ❤️ by Alpha One Labs
